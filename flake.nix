{
  description = "A DBCLI client for Databricks SQL";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs {
          inherit system;
          config.allowUnfree = true;
        };
        python = pkgs.python3;
      in
      {
        packages.default = python.pkgs.buildPythonApplication rec {
          pname = "databricks-sql-cli";
          version = "0.4.0";
          pyproject = true;

          src = ./.;

          nativeBuildInputs = with python.pkgs; [
            poetry-core
          ];

          pythonRelaxDeps = [
            "pandas"
            "databricks-sql-connector"
            "sqlparse"
            "numpy"
            "pygments"
            "prompt-toolkit"
            "click"
            "cli-helpers"
            "configobj"
          ];

          propagatedBuildInputs = with python.pkgs; [
            cli-helpers
            click
            configobj
            databricks-sql-connector
            pandas
            prompt-toolkit
            pygments
            sqlparse
          ];

          nativeCheckInputs = with python.pkgs; [
            pytestCheckHook
          ];

          meta = {
            description = "CLI for querying Databricks SQL";
            mainProgram = "dbsqlcli";
            homepage = "https://github.com/databricks/databricks-sql-cli";
            changelog = "https://github.com/databricks/databricks-sql-cli/releases/tag/v${version}";
            license = pkgs.lib.licenses.unfree; # proprietary
            maintainers = [ ];
          };
        };

        # Development shell
        devShells.default = pkgs.mkShell {
          buildInputs = [
            pkgs.poetry
          ] ++ (with python.pkgs; [
            pytest
            black
          ]);

          shellHook = ''
            echo "databricks-sql-cli development environment"
            echo "Run 'poetry install' to set up dependencies"
          '';
        };

        # App output for 'nix run'
        apps.default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/dbsqlcli";
        };
      }
    );
}
