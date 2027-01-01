# coding=utf-8
"""Read the last lines of Mycodo's log files."""
import collections
import os
import re

# A key that was sent as part of an address, as the web server writes it
API_KEY = re.compile(r'(api_key=)[^&\s"]+')


def hide_api_keys(text):
    """Return the text of a log without the API keys in its addresses."""
    return API_KEY.sub(r'\1(hidden)', text)


def tail_lines(logfile, lines, search=None, search_first=False):
    """
    Return the last lines of a log, including its rotated .1 file, or None if
    the log doesn't exist.

    search keeps only the lines that contain that text (plain text, not a
    pattern). By default the last lines are taken first and then searched;
    with search_first, the last matching lines are returned.

    API keys are hidden before the search, which could otherwise be used to guess them.
    """
    if not os.path.isfile(logfile):
        return None

    paths = [logfile]
    if os.path.isfile(logfile + '.1'):
        paths.insert(0, logfile + '.1')

    search_bytes = search.encode('utf-8') if search else None
    last = collections.deque(maxlen=max(int(lines), 0))
    for path in paths:
        with open(path, 'rb') as file:
            for line in file:
                if b'api_key=' in line:
                    line = hide_api_keys(line.decode('latin-1')).encode('latin-1')
                if search_first and search_bytes and search_bytes not in line:
                    continue
                last.append(line)

    if search_bytes and not search_first:
        last = [line for line in last if search_bytes in line]

    return b''.join(last).decode('latin-1')
