#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'HELP'
assemble.sh PROJECT TASK GRADLE_APK OUTPUT [GRADLE_OPTION ...]
Run the project's Gradle task and export one verified, signed APK to a new path.
GRADLE_APK is the exact output path relative to PROJECT. OUTPUT is relative
to the invoking directory. Use an output directory outside Gradle's build tree.
Uses ./gradlew or GRADLE_BIN (default gradle). Set APKSIGNER to a Build Tools
executable unless it is on PATH. For an unsigned artifact only, set
APK_KEYSTORE, APK_KEY_ALIAS, APK_KS_PASSWORD_FILE and optionally
APK_KEY_PASSWORD_FILE. Provide paths to password files, not password values.
HELP
}
if [[ ${1:-} == --help ]]; then usage; exit 0; fi
if [[ $# -lt 4 ]]; then usage >&2; exit 2; fi
project=$(cd "$1" && pwd -P)
task=$2
artifact="$project/$3"
output=$4
shift 4
if [[ -e "$output" || -L "$output" ]]; then echo "Output already exists: $output" >&2; exit 1; fi
if [[ "$task" == -* ]]; then echo "Expected a Gradle task name" >&2; exit 2; fi
signer=$(command -v "${APKSIGNER:-apksigner}") || { echo "Set APKSIGNER to Android Build Tools apksigner" >&2; exit 2; }
if [[ -x "$project/gradlew" ]]; then runner=./gradlew; else runner=${GRADLE_BIN:-gradle}; fi
(cd "$project" && "$runner" "$task" "$@")
[[ -s "$artifact" ]] || { echo "Gradle output missing: $artifact" >&2; exit 1; }
mkdir -p "$(dirname "$output")"
stage=$(mktemp -d "$(dirname "$output")/.apk-stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
if [[ -n ${APK_KEYSTORE:-} ]]; then
  : "${APK_KEY_ALIAS:?Set the alias of the existing signing key}"
  : "${APK_KS_PASSWORD_FILE:?Set the keystore password file path}"
  if "$signer" verify "$artifact" >/dev/null 2>&1; then
    echo "Gradle already signed this artifact. Unset APK_KEYSTORE or select the unsigned build output." >&2; exit 1
  fi
  args=(--ks "$APK_KEYSTORE" --ks-key-alias "$APK_KEY_ALIAS" --ks-pass "file:$APK_KS_PASSWORD_FILE")
  if [[ -n ${APK_KEY_PASSWORD_FILE:-} ]]; then args+=(--key-pass "file:$APK_KEY_PASSWORD_FILE"); fi
  "$signer" sign "${args[@]}" --out "$stage/export.apk" "$artifact"
else
  cp "$artifact" "$stage/export.apk"
fi
"$signer" verify "$stage/export.apk"
# Publish complete bytes without replacing an existing file, even on concurrent runs.
ln "$stage/export.apk" "$output"
printf '%s\n' "$output"
