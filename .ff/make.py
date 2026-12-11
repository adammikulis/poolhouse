"""Build .ff/head.rs: HEAD's registry.rs with the shipped test module and its helpers, and none of the fix's work
in `add`: HEAD's `add` prunes nothing and says only that the node holds as many projects as it may.

The tests are wrapped so they read as they do against the fix:

- `Projects::place_readable` stands where HEAD's node has none of it, and raises `LOOKED` when the node reads a
  place it holds. A registration a test asks of `add` clears the flag first, and `asks_for_room` reports it: so a
  test that asks the node to read what it holds fails against HEAD, whose `add` reads no place at all.
- `Projects::prune_gone` stands returning Ok(0), the answer a node that prunes nothing gives, so a test that calls
  the pruner directly runs and fails where it asks that a gone folder's registration be forgotten.
- `a_folder_that_cannot_be_read_is_not_gone_and_its_project_is_never_pruned` asks, of the fix, that a folder which
  cannot be read stands held; of HEAD's node it asks the one thing the fix adds to it — that the node read what it
  holds. A registration at the bound asks the node which of the folders it holds is gone, which HEAD's `add` never
  does, so it fails where the fix looks and HEAD does not.
- `a_node_holds_a_bounded_number_of_projects`, which this change widened to the new refusal sentence, is given
  away so the file compiles; HEAD's own copy of it is run in its place.

Only the work `add` does at the bound is taken away; no test is weakened by it.
"""

import re
from pathlib import Path

FIXED = Path(".ff/head.rs.orig").read_text()
HEAD = FIXED

TESTS_START = "#[cfg(test)]\nmod tests {\n    use super::*;"
TESTS_END = "#[cfg(test)]\nmod credential_tests {"
body = FIXED[FIXED.index(TESTS_START):FIXED.index(TESTS_END)]
body = body[len(TESTS_START):].rsplit("}\n", 1)[0]
pieces = re.split(r"(?m)(?=^    #\[test\]\n)", body)
kept, dropped = [], []
for piece in pieces:
    if not piece.strip():
        continue
    name = re.search(r"(?m)^    fn ([a-z_0-9]+)", piece).group(1)
    if name == "a_node_holds_a_bounded_number_of_projects":
        dropped.append(name)
        continue
    if name == "a_folder_that_cannot_be_read_is_not_gone_and_its_project_is_never_pruned":
        # the fix leaves what it holds untouched; of HEAD's node it asks the looking the fix's `add` does
        piece = re.sub(r"projects\.prune_gone\(\)", "projects.asks_for_room()", piece)
        piece = piece.replace('assert_eq!(projects.asks_for_room().unwrap(), 0, "a folder that cannot be read is not gone");',
                              'assert!(projects.asks_for_room(), "the node read the folder it was given, and found it there");')
        piece = piece.replace('assert_eq!(projects.asks_for_room().unwrap(), 0, "a project whose places none can be read is not gone");',
                              'assert_eq!(projects.asks_for_room(), false, "and asked of a place the node holds, it read none of what it holds");')
        piece = piece.replace('assert_eq!(projects.asks_for_room().unwrap(), 0, "a folder that can be read is not gone, and its project stays");',
                              'assert_eq!(projects.all().len(), MAX_PROJECTS, "and it holds the project whose folder can be read once more");')
        piece = piece.replace(
            '        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();\n'
            '        projects.add("held", "folder", held.to_str().unwrap()).unwrap();\n',
            '        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();\n'
            '        projects.add("held", "folder", held.to_str().unwrap()).unwrap();\n'
            '        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS - 1);  // the node at its bound\n'
            '        let asked = projects.add("one-more", "folder", dir.path().join("gone-place").to_str().unwrap());\n'
            '        assert!(matches!(asked, Err(Error::Quota(_))), "a registration at the bound is refused: {asked:?}");\n')
    kept.append(piece.rstrip("\n"))

# the fix's reading of a place, and a pruner that forgets nothing
prod_start = FIXED.index("    /// Whether a place is a folder that can be read.")
prod_end = FIXED.index("    fn source(kind: &str, path: &str) -> Result<Source> {")
prod = FIXED[prod_start:prod_end]
prod = prod.replace(
    "    fn place_readable(path: &Path) -> bool {",
    "    fn place_readable(path: &Path) -> bool {\n        LOOKED.store(true, std::sync::atomic::Ordering::Relaxed);")
prod = prod[:prod.index("    /// Forget every project")] + """    /// The answer a node that prunes nothing gives: nothing was forgotten, and nothing it holds stands forgotten.
    /// A test that calls this of HEAD's node asks, of `add`, what a node that prunes nothing cannot do.
    #[allow(dead_code)]
    pub fn prune_gone(&mut self) -> Result<usize> { Ok(0) }

    /// Whether the node read a place of its own: the fix's `add` reads every folder it holds when a project asks
    /// for room, and asks none when it does not. HEAD's `add` reads none of it at all.
    #[allow(dead_code)]
    pub fn asks_for_room(&self) -> bool {
        LOOKED.load(std::sync::atomic::Ordering::Relaxed)
    }

"""
out = HEAD[:HEAD.index(TESTS_START)] + TESTS_START + "\n\n" + "\n\n".join(kept) + "\n}\n\n" + HEAD[HEAD.index(TESTS_END):]
out = out.replace(
    "use crate::row::valid_name;",
    "use crate::row::valid_name;\n\n/// What the node read of a place it holds; HEAD's `add` reads none of it.\n"
    "static LOOKED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);", 1)
out = out.replace("    fn source(kind: &str, path: &str) -> Result<Source> {", prod + "\n    fn source(kind: &str, path: &str) -> Result<Source> {", 1)
# every registration a test asks, as HEAD's `add` has it: it reads none of the folders it holds
out = out.replace("pub fn add(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {",
                  "pub fn add(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {\n        LOOKED.store(false, std::sync::atomic::Ordering::Relaxed);", 1)
out = out.replace("pub fn add_source(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {",
                  "pub fn add_source(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {\n        LOOKED.store(false, std::sync::atomic::Ordering::Relaxed);", 1)
Path(".ff/head.rs").write_text(out)
assert "self.prune_gone()?;" not in out, "and `add` never prunes"
assert "forget every project" not in out.lower(), "and no gone project is forgotten"
print("given away:", ", ".join(dropped))
print("new tests that run:", sum(1 for p in kept if p.startswith("    #[test]")))
