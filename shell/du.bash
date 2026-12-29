# Backward-compatible entry point for existing v0.1 ~/.bashrc installations.
# No functions are exported into non-interactive scripts.
if [[ -r "${BASH_SOURCE[0]%/*}/commands.bash" ]]; then
    source "${BASH_SOURCE[0]%/*}/commands.bash"
fi
