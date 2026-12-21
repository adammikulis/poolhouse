#!/bin/bash
# The library the Android app declares (app/android/build.gradle, `com.google.zxing:core`), put where Gradle keeps what it downloaded, pinned by
# digest: tests/test_phone_poolkey_enrollment.py compiles the app's sources against it, and a test run fetches nothing.
set -euo pipefail

VERSION=3.5.3
SHA1=ca1349214a356cd7958651b2d5a0e1f3811a9c4b     # the name Gradle's cache gives the file's folder
SHA256=8d8064c1636fdaef7189dd9055c7d59950a8940a12f2293956446ec3c109fd82

folder="$HOME/.gradle/caches/modules-2/files-2.1/com.google.zxing/core/$VERSION/$SHA1"
mkdir -p "$folder"
curl --fail --silent --show-error --location --retry 3 --output "$folder/core-$VERSION.jar" \
  "https://repo1.maven.org/maven2/com/google/zxing/core/$VERSION/core-$VERSION.jar"
if command -v sha256sum > /dev/null; then echo "$SHA256  $folder/core-$VERSION.jar" | sha256sum -c -
else echo "$SHA256  $folder/core-$VERSION.jar" | shasum -a 256 -c -; fi
