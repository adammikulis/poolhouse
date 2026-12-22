"""An ordinary change never picks a near-full run."""

import affected


def test_a_small_selection_is_run_whole():
    files = {f"tests/test_{number}.py" for number in range(affected.LIMIT)}
    assert affected.bounded(affected.Selection(changed=["scripts/x.py"]), files) == (sorted(files), "")


def test_a_near_full_selection_is_cut_to_the_changed_and_named_tests_and_says_so():
    files = {f"tests/test_{number}.py" for number in range(affected.LIMIT + 1)}
    files |= {"tests/test_find_python.py", "tests/test_find_python_venv.py", "tests/test_trees.py", "tests/test_layers.py",
              "tests/test_find_pythonic.py"}
    picked = affected.Selection(changed=["scripts/hooks/find_python.py", "tests/test_trees.py"])
    kept, note = affected.bounded(picked, files)
    assert kept == ["tests/test_find_python.py", "tests/test_find_python_venv.py", "tests/test_layers.py", "tests/test_trees.py"]
    assert str(len(files)) in note and "poolhouse test all tests/" in note


def test_the_selection_of_a_change_is_bounded(tmp_path):
    picked = affected.Selection(files={f"tests/test_{number}.py" for number in range(affected.LIMIT + 1)})
    picked.firm = set(picked.files)
    assert affected.runnable(tmp_path, picked) == []
