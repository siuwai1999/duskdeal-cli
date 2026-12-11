"""Smoke tests for the CLI skeleton."""

from cli.main import build_parser, main


def test_parser_has_subcommands():
    parser = build_parser()
    args = parser.parse_args(["nearby", "--lat", "22.62", "--lng", "120.28"])
    assert args.command == "nearby"
    assert args.chain == "all"


def test_search_command_works(capsys):
    """Search command is now implemented - returns empty result for unknown keyword."""
    assert main(["search", "鹽埕"]) == 0
    # Should return valid JSON now instead of error
    import json
    stdout = capsys.readouterr().out
    data = json.loads(stdout)
    assert data["command"] == "search"
    assert isinstance(data["stores"], list)
