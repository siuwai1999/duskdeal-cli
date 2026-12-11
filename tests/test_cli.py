"""Smoke tests for the CLI skeleton."""

from cli.main import build_parser, main


def test_parser_has_subcommands():
    parser = build_parser()
    args = parser.parse_args(["nearby", "--lat", "22.62", "--lng", "120.28"])
    assert args.command == "nearby"
    assert args.chain == "all"


def test_unimplemented_command_reports_json_error(capsys):
    assert main(["search", "鹽埕"]) == 1
    assert "not_implemented" in capsys.readouterr().err
