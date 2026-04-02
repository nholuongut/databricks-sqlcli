# encoding: utf-8
import os
import json
import hashlib
from datetime import datetime, timezone, timedelta
from typing import Optional
import logging
import sqlparse, click
from databricks import sql as dbsql

from dbsqlcli.packages import special
from dbsqlcli.packages.format_utils import format_status
from databricks.sql.exc import RequestError

from databricks.sql.experimental.oauth_persistence import (
    OAuthPersistence,
    OAuthToken,
    DevOnlyFilePersistence,
)
from databricks.sql.auth.auth import AuthType

logger = logging.getLogger(__name__)

from dbsqlcli import __version__ as CURRENT_VERSION

USER_AGENT_STRING = f"DBSQLCLI/{CURRENT_VERSION}"

DBSQL_CLI_OAUTH_CLIENT_ID = "databricks-cli"
DBSQL_CLI_OAUTH_PORT = 8020
DBSQL_CLI_OAUTH_TOKEN_CACHE_PATH_ENV = "DBSQLCLI_OAUTH_TOKEN_CACHE_PATH"
DBSQL_SDK_OAUTH_CACHE_BASE_PATH = "~/.config/databricks-sdk-py/oauth"
DBSQL_CLI_OAUTH_SCOPES = ["sql", "offline_access"]


class OAuthPersistenceCache(OAuthPersistence):
    def __init__(self):
        self.tokens = {}

    def persist(self, hostname: str, oauth_token: OAuthToken):
        self.tokens[hostname] = oauth_token

    def read(self, hostname: str) -> Optional[OAuthToken]:
        return self.tokens.get(hostname)


oauth_token_cache = OAuthPersistenceCache()
_oauth_response_page_patched = False


def _patch_oauth_response_page():
    """Attempt to auto-close the OAuth callback tab after authentication."""
    global _oauth_response_page_patched
    if _oauth_response_page_patched:
        return

    try:
        from databricks.sql.auth.oauth_http_handler import OAuthHttpSingleRequestHandler
    except Exception:
        return

    OAuthHttpSingleRequestHandler.RESPONSE_BODY_TEMPLATE = """<html>
<head>
  <title>Authentication Complete</title>
  <script>
    window.addEventListener("load", function () {
      try {
        window.close();
      } catch (err) {
      }
      setTimeout(function () {
        var el = document.getElementById("fallback");
        if (el) {
          el.style.display = "block";
        }
      }, 500);
    });
  </script>
</head>
<body>
  <p id="fallback" style="display:none;">
    Authentication completed for {!!!PLACE_HOLDER!!!}. You may close this tab.
  </p>
</body>
</html>"""
    _oauth_response_page_patched = True


def _get_oauth_persistence() -> OAuthPersistence:
    """Default to SDK-compatible cache, with env var override for legacy behavior."""
    cache_path = os.getenv(DBSQL_CLI_OAUTH_TOKEN_CACHE_PATH_ENV)
    if cache_path:
        return DevOnlyFilePersistence(os.path.expanduser(cache_path))
    return DatabricksSDKOAuthPersistence(
        client_id=DBSQL_CLI_OAUTH_CLIENT_ID,
        scopes=DBSQL_CLI_OAUTH_SCOPES,
        base_path=DBSQL_SDK_OAUTH_CACHE_BASE_PATH,
    )


class DatabricksSDKOAuthPersistence(OAuthPersistence):
    """OAuth persistence adapter that matches databricks-sdk-py cache layout."""

    def __init__(self, client_id: str, scopes=None, base_path=None):
        self.client_id = client_id
        self.scopes = scopes or []
        self.base_path = os.path.expanduser(base_path or DBSQL_SDK_OAUTH_CACHE_BASE_PATH)

    @staticmethod
    def _normalize_hostname(hostname: str) -> str:
        maybe_scheme = "https://" if not hostname.startswith("https://") else ""
        maybe_trailing_slash = "/" if not hostname.endswith("/") else ""
        return f"{maybe_scheme}{hostname}{maybe_trailing_slash}"

    def _filename(self, hostname: str) -> str:
        hash_obj = hashlib.sha256()
        normalized_hostname = self._normalize_hostname(hostname)
        for chunk in [normalized_hostname, self.client_id, ",".join(self.scopes)]:
            hash_obj.update(chunk.encode("utf-8"))
        return os.path.join(self.base_path, f"{hash_obj.hexdigest()}.json")

    def persist(self, hostname: str, oauth_token: OAuthToken):
        os.makedirs(self.base_path, exist_ok=True)
        file_path = self._filename(hostname)

        # Keep the SDK-compatible structure: {"token": {...}}
        # Use an expired timestamp to force a refresh from refresh_token on next use.
        payload = {
            "token": {
                "access_token": oauth_token.access_token,
                "refresh_token": oauth_token.refresh_token,
                "token_type": "Bearer",
                "expiry": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
            }
        }
        with open(file_path, "w") as outfile:
            json.dump(payload, outfile)
        os.chmod(file_path, 0o600)

    def read(self, hostname: str) -> Optional[OAuthToken]:
        file_path = self._filename(hostname)
        try:
            with open(file_path, "r") as infile:
                token_as_json = json.load(infile)
                token = token_as_json.get("token") or {}
                access_token = token.get("access_token")
                refresh_token = token.get("refresh_token")
                if not access_token:
                    return None
                return OAuthToken(access_token, refresh_token)
        except Exception:
            return None


class SQLExecute(object):
    DATABASES_QUERY = "SHOW DATABASES"

    def __init__(self, hostname, http_path, access_token, database, auth_type=None):
        self.hostname = hostname
        self.http_path = http_path
        self.access_token = access_token
        self.database = database or "default"
        self.auth_type = auth_type

        self.connect(database=self.database)

    def connect(self, database=None):
        self.close_connection()

        oauth_params = {}
        if self.auth_type == AuthType.DATABRICKS_OAUTH.value:
            _patch_oauth_response_page()
            oauth_params = {
                "auth_type": self.auth_type,
                "experimental_oauth_persistence": _get_oauth_persistence(),
                "oauth_client_id": DBSQL_CLI_OAUTH_CLIENT_ID,
                "oauth_redirect_port": DBSQL_CLI_OAUTH_PORT,
            }

        conn = dbsql.connect(
            server_hostname=self.hostname,
            http_path=self.http_path,
            access_token=self.access_token,
            schema=database,
            user_agent_entry=USER_AGENT_STRING,
            **oauth_params,
        )

        self.database = database or self.database

        self.conn = conn

    def reconnect(self):

        self.close_connection()
        self.connect(database=self.database)

    def close_connection(self):
        """Close any open connection and remove the `conn` attribute"""

        if not hasattr(self, "conn"):
            return

        try:
            self.conn.close()
        except AttributeError as e:
            logger.debug("There is no active connection to close.")
            delattr(self, "conn")
        except RequestError as e:
            message = "The connection is no longer active and will be recycled. It was probably was timed-out by SQL gateway"
            click.echo(message)
            logger.debug(f"{message}: {e}")
        finally:
            delattr(self, "conn")

    def run(self, statement):
        """Execute the sql in the database and return the results.

        The results are a list of tuples. Each tuple has 4 values
        (title, rows, headers, status).
        """
        # Remove spaces and EOL

        statement = statement.strip()
        if not statement:  # Empty string
            yield (None, None, None, None)

        # Split the sql into separate queries and run each one.
        components = sqlparse.split(statement)

        for sql in components:
            # Remove spaces, eol and semi-colons.
            sql = sql.rstrip(";")

            # \G is treated specially since we have to set the expanded output.
            if sql.endswith("\\G"):
                special.set_expanded_output(True)
                sql = sql[:-2].strip()

            attempts = 0
            while attempts in [0, 1]:
                with self.conn.cursor() as cur:
                    try:
                        try:
                            for result in special.execute(cur, sql):
                                yield result
                            break
                        except special.CommandNotFound:  # Regular SQL
                            cur.execute(sql)
                            yield self.get_result(cur)
                            break
                    except EOFError as e:  # User enters `exit`
                        raise e
                    except RequestError as e:
                        logger.error(
                            f"SQL Gateway was timed out. Attempting to reconnect. Attempt {attempts+1}. Error: {e}"
                        )
                        attempts += 1
                        self.reconnect()

    def get_result(self, cursor):
        """Get the current result's data from the cursor."""
        title = headers = None

        # cursor.description is not None for queries that return result sets,
        # e.g. SELECT or SHOW.
        if cursor.description is not None:
            headers = [x[0] for x in cursor.description]
            rows = cursor.fetchall()
            status = format_status(rows_length=len(rows), cursor=cursor)
        else:
            logger.debug("No rows in result.")
            rows = None
            status = format_status(rows_length=None, cursor=cursor)
        return (title, rows, headers, status)

    def tables(self):
        """Yields table names."""

        TABLE_NAME = 2
        with self.conn.cursor() as cur:
            data = cur.tables(schema_name=self.database).fetchall()
            _tables = [i[TABLE_NAME] for i in data]

        for row in _tables:
            yield (row,)

    def table_columns(self, tables):
        """Yields column names."""

        TABLE_NAME = 2
        COLUMN_NAME = 3

        _all_tables = [i for i in self.tables()]

        with self.conn.cursor() as cur:
            if len(_all_tables) < 100:
                data = cur.columns(schema_name=self.database).fetchall()
                _columns = [(i[TABLE_NAME], i[COLUMN_NAME]) for i in data]
            else:
                _columns = []
                for table in tables:
                    try:
                        data = cur.columns(
                            schema_name=self.database, table_name=table
                        ).fetchall()
                        _transformed = [(i[TABLE_NAME], i[COLUMN_NAME]) for i in data]
                        _columns.extend(_transformed)
                    except Exception as e:
                        logger.debug(f"Error fetching columns for {table}: {e}")

        for row in _columns:
            if row[0] in tables:
                yield row[0], row[1]

    def databases(self):
        with self.conn.cursor() as cur:
            _databases = cur.schemas().fetchall()
            return [x[0] for x in _databases]
