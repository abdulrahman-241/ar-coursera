#!/usr/bin/env bash
#
# coursera-dl installer — sets up everything on Linux
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
BIN_LINK="/usr/local/bin/coursera-dl"

echo ""
echo "  ╔══════════════════════════════════════════╗"
echo "  ║   coursera-dl — Installer for Linux      ║"
echo "  ╚══════════════════════════════════════════╝"
echo ""

# ── 1. Check Python 3.10+ ────────────────────────────────────────────────────

PYTHON=""
for candidate in python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" &>/dev/null; then
        ver=$("$candidate" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
        major=$(echo "$ver" | cut -d. -f1)
        minor=$(echo "$ver" | cut -d. -f2)
        if [ "$major" -ge 3 ] && [ "$minor" -ge 10 ]; then
            PYTHON="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    echo "ERROR: Python 3.10+ is required but not found."
    echo "  Install it with:"
    echo "    Ubuntu/Debian:  sudo apt install python3 python3-venv python3-pip"
    echo "    Fedora:         sudo dnf install python3"
    echo "    Arch:           sudo pacman -S python"
    exit 1
fi

echo "✔ Found Python: $PYTHON ($("$PYTHON" --version))"

# ── 2. yt-dlp is installed INSIDE the venv in step 4 (v2.2 fix).
# The old script installed it with --user outside the venv, so the
# venv's `python -m yt_dlp` fallback failed and videos fell back to
# direct download only.

# ── 3. Create virtual environment ────────────────────────────────────────────

if [ ! -d "$VENV_DIR" ]; then
    echo "→ Creating virtual environment at ${VENV_DIR}..."
    "$PYTHON" -m venv "$VENV_DIR"
fi

source "${VENV_DIR}/bin/activate"
echo "✔ Virtual environment activated"

# ── 4. Install Python dependencies ───────────────────────────────────────────

echo "→ Installing Python dependencies..."
pip install --upgrade pip --quiet
pip install requests rich yt-dlp --quiet
echo "✔ Dependencies installed (requests, rich, yt-dlp)"

# ── 5. Make the script executable ────────────────────────────────────────────

chmod +x "${SCRIPT_DIR}/coursera-dl.py"
echo "✔ Made coursera-dl.py executable"

# ── 6. Create a wrapper launcher script ──────────────────────────────────────

WRAPPER="${SCRIPT_DIR}/coursera-dl"
cat > "$WRAPPER" <<WRAPPER_EOF
#!/usr/bin/env bash
# coursera-dl launcher — activates venv and runs the downloader
SCRIPT_DIR="\$(cd "\$(dirname "\$0")" && pwd)"
source "\${SCRIPT_DIR}/.venv/bin/activate"
exec python3 "\${SCRIPT_DIR}/coursera-dl.py" "\$@"
WRAPPER_EOF

chmod +x "$WRAPPER"
echo "✔ Created launcher: ${WRAPPER}"

# ── 7. Optionally symlink to PATH ────────────────────────────────────────────

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Installation complete! 🎉"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "  Usage:"
echo "    ${WRAPPER} --cauth \"YOUR_CAUTH_COOKIE\" --list"
echo "    ${WRAPPER} --cauth \"YOUR_CAUTH_COOKIE\" --course machine-learning"
echo "    ${WRAPPER} --cookies cookies.txt --all"
echo ""
echo "  To install system-wide (optional):"
echo "    sudo ln -sf ${WRAPPER} ${BIN_LINK}"
echo ""
echo "  How to get your CAUTH cookie:"
echo "    1. Log into https://www.coursera.org in your browser"
echo "    2. Open DevTools (F12) → Application → Cookies → coursera.org"
echo "    3. Copy the value of the 'CAUTH' cookie"
echo ""
