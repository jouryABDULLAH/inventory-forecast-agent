"""Tool registry exposes purchase proposals."""

from src.tools import get_tools


def test_purchase_proposal_registered():
    names = [tool.name for tool in get_tools()]
    assert names.count("propose_purchase_request") == 1
    assert names.count("execute_proposal") == 1
    assert "create_purchase_request" not in names
