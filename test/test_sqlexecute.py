import unittest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import databricks
from databricks.sql.auth.auth import AuthType
from databricks.sql.experimental.oauth_persistence import (
    DevOnlyFilePersistence,
    OAuthToken,
)
from dbsqlcli.sqlexecute import (
    SQLExecute,
    DBSQL_CLI_OAUTH_CLIENT_ID,
    DBSQL_CLI_OAUTH_PORT,
    DBSQL_CLI_OAUTH_TOKEN_CACHE_PATH_ENV,
    DBSQL_CLI_OAUTH_SCOPES,
    DatabricksSDKOAuthPersistence,
)

HTTP_PATH = "arg/path/to/endpoint"
HOST_NAME = "arg.cloud.databricks.com"
ACCESS_TOKEN = "dapi_argRandomAccessKey"


class SQLExecuteTests(unittest.TestCase):
    @patch("databricks.sql.connect")
    def test_connect_with_token(self, mock_connect):
        dummy_conn = MagicMock()
        mock_connect.return_value = dummy_conn
        executor = SQLExecute(
            hostname=HOST_NAME,
            http_path=HTTP_PATH,
            access_token=ACCESS_TOKEN,
            database="default",
        )

        assert executor.conn == dummy_conn

        args, kwargs = mock_connect.call_args
        assert kwargs.get("server_hostname") == HOST_NAME
        assert kwargs.get("access_token") == ACCESS_TOKEN

    @patch("databricks.sql.connect")
    def test_connect_with_oauth(self, mock_connect):
        dummy_conn = MagicMock()
        mock_connect.return_value = dummy_conn
        executor = SQLExecute(
            hostname=HOST_NAME,
            http_path=HTTP_PATH,
            access_token="",
            database="default",
            auth_type=AuthType.DATABRICKS_OAUTH.value,
        )

        assert executor.conn == dummy_conn

        args, kwargs = mock_connect.call_args
        assert kwargs.get("server_hostname") == HOST_NAME
        assert kwargs.get("auth_type") == AuthType.DATABRICKS_OAUTH.value
        assert kwargs.get("oauth_client_id") == DBSQL_CLI_OAUTH_CLIENT_ID
        assert kwargs.get("oauth_redirect_port") == DBSQL_CLI_OAUTH_PORT
        assert isinstance(
            kwargs.get("experimental_oauth_persistence"), DatabricksSDKOAuthPersistence
        )

    @patch("databricks.sql.connect")
    @patch.dict(
        "os.environ",
        {DBSQL_CLI_OAUTH_TOKEN_CACHE_PATH_ENV: "~/tmp/dbsqlcli-oauth-token-cache.json"},
    )
    def test_connect_with_oauth_file_persistence(self, mock_connect):
        dummy_conn = MagicMock()
        mock_connect.return_value = dummy_conn
        SQLExecute(
            hostname=HOST_NAME,
            http_path=HTTP_PATH,
            access_token="",
            database="default",
            auth_type=AuthType.DATABRICKS_OAUTH.value,
        )

        args, kwargs = mock_connect.call_args
        assert isinstance(
            kwargs.get("experimental_oauth_persistence"), DevOnlyFilePersistence
        )

    def test_sdk_persistence_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            persistence = DatabricksSDKOAuthPersistence(
                client_id=DBSQL_CLI_OAUTH_CLIENT_ID,
                scopes=DBSQL_CLI_OAUTH_SCOPES,
                base_path=tmp_dir,
            )
            token = OAuthToken("access-token", "refresh-token")
            persistence.persist(HOST_NAME, token)

            loaded = persistence.read(HOST_NAME)
            assert loaded is not None
            assert loaded.access_token == "access-token"
            assert loaded.refresh_token == "refresh-token"
            assert len(list(Path(tmp_dir).glob("*.json"))) == 1
