#!/usr/bin/env bash
set -euo pipefail
app_dir=$(cd -- "$(dirname -- "$0")" && pwd)
build=$(mktemp -d /tmp/9esim-lpac.XXXXXX)
archive="$build/lpac.tar.gz"
curl --fail --silent --show-error --location \
  https://codeload.github.com/estkme-group/lpac/tar.gz/c2fcf5e4b21c712d54e35a11da2ad9ad134fb821 -o "$archive"
mkdir "$build/src"
tar -xzf "$archive" -C "$build/src" --strip-components=1
# Backport the stdio APDU fixes from upstream main.
python3 - "$build/src/driver/apdu/stdio.c" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
source = path.read_text()
before = '    while (fgets(buffer, sizeof(buffer), fp) != NULL) {'
assert source.count(before) == 1
source = source.replace(before, "    (*obuf)[0] = '\\0';\n\n" + before)
assert source.count('    if (json_request(') == 3
path.write_text(source.replace('    if (json_request(', '    if (!json_request('))
PY
cmake -S "$build/src" -B "$build/build" \
  -DCMAKE_TOOLCHAIN_FILE="$build/src/cmake/linux-mingw64.cmake" \
  -DLPAC_WITH_HTTP_CURL=OFF -DCMAKE_BUILD_TYPE=Release -DCMAKE_INTERPROCEDURAL_OPTIMIZATION=OFF
cmake --build "$build/build" --parallel 6
mkdir -p -- "$app_dir/engine"
cp -- "$build/build/output/lpac.exe" "$app_dir/engine/lpac.exe"
for license in AGPL-3.0-only LGPL-2.1-only MIT CC0-1.0; do
  cp -- "$build/src/LICENSES/$license.txt" "$app_dir/engine/LICENSE-$license.txt"
done
