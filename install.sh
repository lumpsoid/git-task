#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SOURCE="$SCRIPT_DIR/git-task"
TARGET_DIR="$HOME/.local/bin"
TARGET="$TARGET_DIR/git-task"

if [ ! -f "$SOURCE" ]; then
    echo "error: $SOURCE not found" >&2
    exit 1
fi

case ":$PATH:" in
    *":$TARGET_DIR:"*)
        ;;
    *)
        echo "warning: $TARGET_DIR is not in your PATH"
        echo "add this to your shell profile:"
        echo "    export PATH=\"\$HOME/.local/bin:\$PATH\""
        ;;
esac

mkdir -p "$TARGET_DIR"
ln -sf "$SOURCE" "$TARGET"
chmod +x "$SOURCE"

echo "linked $TARGET -> $SOURCE"
