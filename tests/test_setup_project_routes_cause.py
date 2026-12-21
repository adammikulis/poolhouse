"""A folder refused by the project routes says why: the exception's type and message come back, not one fixed sentence."""

from poolhouse.fleet import setup_project_routes


def test_the_cause_names_the_exception_and_its_message(capsys):
    text = setup_project_routes.cause(RuntimeError("source snapshot: C:/x is not private to this account"))
    assert text == "RuntimeError: source snapshot: C:/x is not private to this account"
    assert "RuntimeError" in capsys.readouterr().err
