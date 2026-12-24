# Code scanning: closed alerts and why

GitHub scans the default branch and pull requests with CodeQL (default setup, default query suite). It does not scan pull
requests from forks. A closed alert on GitHub has room for 280 characters. The full reasons are here.

An alert is closed only after someone read the code behind it, tested what it claims, and wrote the result down in this
file. When that code changes, judge it again: the old reason may no longer hold.

## Alerts 1 to 5 (23 December 2026)

These are all the alerts of the first scan, of version 0.4.0. The same five came back when we ran CodeQL ourselves with
the larger `security-extended` suite.

| Alert | Rule | Where | Closed as |
|---|---|---|---|
| 1 | `py/weak-sensitive-data-hashing` | `hash_token` in `src/commonbook/mcp/server.py` | false positive |
| 2 | `py/incomplete-url-substring-sanitization` | `_url_refers_to` in `integrations/claude-code/hooks/commonbook_hint.py` | false positive |
| 3 | `py/overly-large-range` | `_INVISIBLE` in `integrations/claude-code/hooks/commonbook_hint.py` | false positive |
| 4 | `py/overly-large-range` | `_CONTROL` in `src/commonbook/db/store.py` | false positive |
| 5 | `py/clear-text-storage-sensitive-data` | `tests/test_skills_scan.py` | used in tests |

### Alert 1: SHA-256 for a password

**What the scanner says.** A password is hashed with SHA-256, which is too fast for passwords.

**What the code does.** `commonbook-mcp --hash-token` reads a bearer token from the terminal and prints its SHA-256. The
server keeps that hash and not the token. The scanner calls the value a password because the token is read with Python's
`getpass`, which hides what you type.

**Why it is not a problem.** A slow hash such as Argon2 protects a secret that people choose, because an attacker who has
the hash can guess such a secret. A token is a random value. Commonbook makes tokens on the admin page with 32 random
bytes (256 bits) from Python's `secrets`, and the documentation says to use `openssl rand -hex 32`, which gives the same
amount. Nobody can try that many values, so a slow hash adds nothing. It would add work to every request, because the
server checks the token on each one.

NIST draws the same line for look-up secrets, which are also random values that the server hands out. Those of less than
112 bits need a password hash, and longer ones may be stored with an ordinary approved hash
([SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html)).

**What remains.** The server cannot see whether a token that you made yourself is random. It only refuses one of fewer
than 32 characters. A long token that is easy to guess is a risk, with any hash. This is in the known limitations in
[SECURITY.md](../SECURITY.md).

### Alert 2: a host name found anywhere in a URL

**What the scanner says.** The text `raw.githubusercontent.com` may be at any position in the URL, so a hostile address
that contains it could pass the check.

**What the code does.** It parses the URL with `urlsplit` and puts the host name and the network location in a Python set.
Then it asks whether `raw.githubusercontent.com` is in that set. In a set, `in` compares whole values. It does not look for
a piece of text inside a longer one. The rule reports every `in` with a text that looks like a host name, whatever is on
the other side.

**What we tested.** The real address matches. These do not:

- `https://raw.githubusercontent.com.evil.example/...`
- `https://evil.example/raw.githubusercontent.com/...`
- `https://raw.githubusercontent.com@evil.example/...`
- `https://notraw.githubusercontent.com/...`

**What it is used for.** The answer only decides whether a hint that was shown counts as used. The hook does not fetch the
URL and gives nobody access because of it.

### Alert 3: a character range that overlaps another

**What the scanner says.** A range in the class overlaps the range from U+FFFD to U+FFFD.

**What the code does.** `_INVISIBLE` removes characters that show nothing or change the reading order, before text from a
repository goes to an agent. Such characters can hide an instruction from a person who reads the text.

**What we tested.** We tried the pattern on every Unicode code point. It matches exactly the characters in the comment
above it. It does not match U+FFFD, it matches no printable ASCII character, and no two ranges overlap. The range that the
alert names is not in our pattern. The class has characters above U+FFFF, and we think the scanner reads those wrongly,
but we did not confirm that.

### Alert 4: a character range that is wider than it looks

**What the scanner says.** The range from U+000B to U+001F is suspicious, because it may match more than was meant.

**What the code does.** `_CONTROL` removes control characters from text before it is stored. PostgreSQL refuses the
character NUL in text, and the other control characters do not belong in a stored field. Tab (U+0009) and newline (U+000A)
do, so the pattern has two ranges with a gap between them. The second one starts at U+000B for that reason.

**What we tested.** On every Unicode code point, the pattern matches U+0000 to U+0008, U+000B to U+001F, and U+007F. That is
what the code is for. Tab and newline stay, and no printable character is removed. The rule reports ranges of ten or more
ASCII characters that begin or end with something other than a letter or digit. A range of control characters always does.

### Alert 5: a secret stored in clear text

**What the scanner says.** A secret is written to a file without encryption.

**What the code does.** This is a test. It writes a made-up value, a constant at the top of the test file, to a `.env` file
in the temporary folder that pytest makes for the test. Then it checks that sharing a skill leaves that file out. The test
needs a readable value: it proves that a real one would not leave the machine. The value gives access to nothing.

## What GitHub's scan does not see

The JavaScript of the admin page and the portal is inside Python files. CodeQL reads it there as text, so GitHub does not
check it. We ran CodeQL with `security-extended` on the two rendered pages on 23 December 2026: no alerts.

We leave two options off. The `security-extended` suite found nothing extra in the Python code. The threat model `local`
also distrusts settings and files of the user who runs the program. It gave about sixty more alerts, mostly on paths that
this user sets.

## Alert 6 (24 December 2026)

| Alert | Rule | Where | Closed as |
|---|---|---|---|
| 6 | `py/overly-large-range` | `_CONTROL` in `src/commonbook/db/store.py` | false positive |

This is alert 4 under a new number. Version 0.7.0 added two lines directly below the pattern and did not change the pattern
itself. The scan of that version closed alert 4 as fixed and opened alert 6 on the same line. We think GitHub recognises an
alert by the lines around it.

**What we tested.** We ran the test of alert 4 again on the pattern in version 0.7.0, on every Unicode code point. It matches
the 31 control characters it is meant for and nothing else. The reason under alert 4 still holds.
