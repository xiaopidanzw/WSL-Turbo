"""Common terminal display helpers for the default WSL DrvFs mount."""
import os
import re
import stat


def colors(tree=False):
    raw = os.environ.get("TREE_COLORS" if tree else "LS_COLORS") or os.environ.get("LS_COLORS")
    if tree and not raw:
        return {}
    values = {"ow": "34;42", "ex": "01;32", "di": "01;34", "ln": "01;36", "mi": "00"}
    for field in (raw or "").split(":"):
        name, _, value = field.partition("=")
        if re.fullmatch(r"[0-9;]+", value):
            values[name] = value
    return values


def paint(text, palette, key):
    if not palette or key not in palette:
        return text
    return "\033[" + palette[key] + "m" + text + "\033[0m"


def style(mode):
    if stat.S_ISDIR(mode):
        return "ow" if mode & stat.S_IWOTH else "di"
    return "ex" if mode & 0o111 else "fi"


def link_info(path):
    try:
        target = os.readlink(path)
    except OSError:
        return None, 0
    try:
        mode = os.stat(path).st_mode
    except OSError:
        mode = 0
    return target, mode
