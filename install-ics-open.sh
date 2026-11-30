#!/usr/bin/env bash
# Install ics-open as the default handler for .ics/.vcs files (per user, no sudo).
#   ./install-ics-open.sh [--client CLIENT_SECRET.json]   install / update
#   ./install-ics-open.sh --uninstall                     remove handler (keeps tokens/config)
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP="$APPS_DIR/ics-open.desktop"
SETTINGS_DESKTOP="$APPS_DIR/ics-open-settings.desktop"
MIMEAPPS="${XDG_CONFIG_HOME:-$HOME/.config}/mimeapps.list"
MIME_TYPES=(text/calendar text/x-vcalendar application/ics)

usage() { sed -n '2,4s/^# \{0,1\}//p' "$0"; }

uninstall() {
    rm -f "$BIN_DIR/ics-open" "$DESKTOP" "$SETTINGS_DESKTOP"
    if [[ -f "$MIMEAPPS" ]]; then
        sed -i -e 's/ics-open\.desktop;\{0,1\}//g' -e '/^[^=[]*=$/d' "$MIMEAPPS"
    fi
    if [[ -f /var/lib/snapd/desktop/applications/thunderbird_thunderbird.desktop ]]; then
        xdg-mime default thunderbird_thunderbird.desktop text/calendar
    fi
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
    echo "ics-open handler removed (tokens and config in ~/.config/ics-open kept)."
}

CLIENT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --client) CLIENT="${2:?--client needs a file}"; shift 2 ;;
        --uninstall) uninstall; exit 0 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

python3 - <<'EOF' || { echo "Python 3.10+ is required." >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)
EOF
command -v zenity >/dev/null || echo "Warning: zenity not found (sudo apt install zenity); dialogs will not work." >&2

chmod +x "$REPO_DIR/ics-open"
mkdir -p "$BIN_DIR" "$APPS_DIR"
ln -sfn "$REPO_DIR/ics-open" "$BIN_DIR/ics-open"

cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=ics-open
GenericName=Calendar invitation importer
Comment=Add, update or cancel .ics/.vcs invitations in Google Calendar
Exec=$BIN_DIR/ics-open --gui %F
Icon=x-office-calendar
Terminal=false
NoDisplay=true
Categories=Office;Calendar;
MimeType=$(IFS=';'; echo "${MIME_TYPES[*]}");
EOF

cat > "$SETTINGS_DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=ics-open calendars
GenericName=Calendar invitation importer settings
Comment=Rename, colour, exclude or import the calendars ics-open adds invitations to
Exec=$BIN_DIR/ics-open settings
Icon=x-office-calendar
Terminal=false
Categories=Office;Calendar;Settings;
EOF

update-desktop-database "$APPS_DIR" 2>/dev/null || true
xdg-mime default ics-open.desktop "${MIME_TYPES[@]}"

if [[ -n "$CLIENT" ]]; then
    "$BIN_DIR/ics-open" auth set-client "$CLIENT"
fi

echo "Installed:"
echo "  command:  $BIN_DIR/ics-open -> $REPO_DIR/ics-open"
echo "  handler:  $DESKTOP"
echo "  settings: $SETTINGS_DESKTOP  (app menu: 'ics-open calendars')"
for t in "${MIME_TYPES[@]}"; do echo "  default for $t: $(xdg-mime query default "$t")"; done
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "Note: add $BIN_DIR to PATH to run 'ics-open' from a terminal." ;; esac
[[ -f "${XDG_CONFIG_HOME:-$HOME/.config}/ics-open/client_secret.json" ]] \
    || echo "Next: ics-open auth set-client /path/to/client_secret_….json"
echo "Then:  ics-open calendars import   (Google calendars from Thunderbird; authorizes their accounts)"
echo "       ics-open calendars discover / add   (other Google calendars; accounts via: ics-open auth add)"
