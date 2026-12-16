#!/bin/bash
# The Python the macOS CI jobs run the tests with: a plain prefix build (conda-forge's, through Miniforge pinned by version and digest), put first on the
# PATH of the following steps.
#
# actions/setup-python installs python.org's framework build on macOS. Its `bin/python3.13` is a stub that starts `Python.app/Contents/MacOS/Python` with an
# argv of its own, so a process started under a name (a stand-in for a model server, an installed service) shows the interpreter's path instead, a runtime
# built from it does not start on its own (its standard library is found by the framework's absolute path), and it is group-writable, which the managed
# dependency check refuses. A developer's Mac runs a plain build (pyenv, a source build): the tests were written for one.
set -euo pipefail

VERSION=26.9.4-2
SHA256=fb567612b76f4ef46de326f04425dbe381b6afc6a66c545f5043255a5ef34258
PYTHON=3.13

installer="$RUNNER_TEMP/miniforge.sh"
curl --fail --silent --show-error --location --retry 3 --output "$installer" \
  "https://github.com/conda-forge/miniforge/releases/download/$VERSION/Miniforge3-MacOSX-arm64.sh"
echo "$SHA256  $installer" | shasum -a 256 -c -
bash "$installer" -b -p "$RUNNER_TEMP/miniforge"
"$RUNNER_TEMP/miniforge/bin/conda" create --yes --quiet --prefix "$RUNNER_TEMP/python" "python=$PYTHON"

echo "$RUNNER_TEMP/python/bin" >> "$GITHUB_PATH"
# conda-forge marks its interpreter as externally managed: it is the job's own, built for the job and thrown away with it
echo "PIP_BREAK_SYSTEM_PACKAGES=1" >> "$GITHUB_ENV"
