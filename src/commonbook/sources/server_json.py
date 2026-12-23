# SPDX-License-Identifier: AGPL-3.0-or-later
"""The server.json of a shared MCP server: what a program needs to connect to it, in the official MCP format.

server.schema.json is the schema of 2025-12-11, unchanged but for its layout, from
https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json (the MCP project, MIT License in transition
to Apache-2.0). check() holds a file to that schema, to the rules the official registry checks beside it (names, versions,
URLs and their variables, arguments), and to one rule of Commonbook: a place that by its name is for a secret says so with
`isSecret` and never holds a value, whatever the value looks like. Such a place is an input, but also "--token abc" in an
argument, "X_TOKEN=abc" after docker's -e, "Authorization: Bearer abc" and "?key=abc" in an address. What passes is a
placeholder such as <your token> or {token}. A secret in a place with an ordinary name is only found when it looks random,
so a person still has to read the file. A refusal names the place and the rule, never a value.
"""
from __future__ import annotations

import functools
import json
import re
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping
from importlib import resources
from types import MappingProxyType

from jsonschema import Draft7Validator
from jsonschema.exceptions import ValidationError

SCHEMA_URL = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
# As the official registry reads a name: both parts start and end with a letter or digit.
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]*[a-zA-Z0-9]/[a-zA-Z0-9][a-zA-Z0-9._-]*[a-zA-Z0-9]")
# A range where one version belongs: ^1.2, >=1.0, 1.2.x, "1.0 - 2.0", "1.2 || 1.3".
_RANGE = re.compile(r"\s*[\^~<>=].*|.*\s-\s.*|.*\|\|.*|\s*v?(?=[\d.]*[xX*])(?:\d+|[xX*])(?:\.(?:\d+|[xX*])){1,2}(?:-[0-9A-Za-z.-]+)?\s*")
_TEMPLATE = re.compile(r"\{([^{}]*)\}")
_KEY = re.compile(r"[A-Za-z0-9$_./-]{1,80}")
_BREAKS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_OCI = re.compile(r"[^\s@]+(?:@sha256:[a-f0-9]{64}|/[^\s@/:]+:(?!latest$)[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}(?:@sha256:[a-f0-9]{64})?)")
NAME_MAX = 200  # characters in the name of a header, variable or argument; the name is read again for every choice
DEPTH_MAX = 20  # objects and lists inside each other; a server.json without _meta needs 8
NEEDS_VERSION = ("npm", "pypi", "nuget", "cargo")
# A name that says its value is a secret: a part of it, or one of its words (AUTH_KEY, --pat, clientKey).
_SECRET = re.compile(r"(?i)password|passwd|passphrase|secret|token(?!s|i[sz])|api[_-]?key|access[_-]?key|private[_-]?key"
                     r"|credential|authorization|cookie")
_SECRET_WORDS = frozenset("auth bearer cred creds jwt key keys pass pat pw pwd sas sig signature".split())
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# Names that are only about a secret, by their last word (TOKEN_URL, authType) or with it stuck to the secret (tokenurl).
_ABOUT_WORDS = frozenset(
    "algorithm audience budget cache count data dir directory domain enabled endpoint env expiry file format header host "
    "issuer length lifetime limit method mode model name param path port prefix profile provider realm region required "
    "scheme scope scopes seconds server service size sock socket storage store timeout ttl type uri url usage version volume"
    .split())
_ABOUT = re.compile(r"(?i)(?:password|secret|token|key)(?:endpoint|ur[il]|path|file|dir|type|name)$")
# "key" behind one of these is no secret (PROJECT_KEY, sort-key), nor is a switch such as --no-auth.
_PLAIN_KEYS = frozenset("cache foreign group index issue object partition primary project public row sort".split())
_SWITCHES = frozenset("allow disable enable no require skip use with without".split())
_BRACED = r"\$?\{[A-Za-z_][\w:.-]{0,60}\}"  # {token}, ${API_KEY}, ${input:token}
_MASK = r"(?:[A-Za-z]{1,8}[-_]){0,3}[A-Za-z]{0,6}(?:[xX]{3,}|\*{3,}|\.{3}|\u2026)"  # ghp_xxxx, sk-..., ***
# What stands where a user fills in a value of their own.
_FILL_IN = re.compile(rf"(?:<[A-Za-z][A-Za-z _-]{{0,60}}>|{_BRACED}|\$[A-Z][A-Z0-9_]{{0,60}}|%[A-Z][A-Z0-9_]{{0,60}}%|{_MASK}"
                      r"|(?i:your)[-_ ](?:[A-Za-z]+[-_ ]){0,5}(?i:key|token|secret|password|pat|here|value|credentials))")
_GUIDANCE = re.compile(r"(?i)(?<![a-z])(?:your|enter|paste|example|e\.g|format|personal|access|api|key|token|password|secret|here"
                       r"|optional|required)(?![a-z])")
_SCHEME = re.compile(r"(?i)(?:bearer|basic|token|digest)\s+")
# Values that say how, or whether, and are never the secret itself: --auth none, --token true.
_MODES = frozenset("true false yes no on off none null 0 1 basic bearer digest oauth oauth2 oidc token apikey api-key env "
                   "stdin prompt".split())
# The same behind a name that ends in "auth", and the words that make a number behind a name a count.
_METHODS = frozenset("auth0 aws azure browser cognito device entra gcp github gitlab google iam jwt kerberos keycloak ldap "
                     "microsoft mtls ntlm okta pkce saml sso".split())
_COUNTS = frozenset("max maximum min minimum num".split())
NOT_SECRET = "; when it is no secret, leave the value out all the same and write it in the description"
_FILE = re.compile(r"(?:~|\.{1,2})?(?:/[A-Za-z0-9_.-]{1,60}){1,12}\.(?:json|pem|key|crt|pub|ya?ml|toml|txt)")
# A name inside a text and what binds it to a value: --token=x, X_TOKEN=x, ?key=x, "X-Api-Key: x", --token x. A name and a
# row of spaces are read in one way only, and once, so this is linear.
_PAIR = re.compile(r"(?<![A-Za-z0-9_.-])(?P<name>[A-Za-z0-9_.-]++)(?:(?P<sign>['\"]?\s*+[=:]\s*+)|\s++)")
# The value behind it. It is bounded, because values can overlap: in a=b=c that of a holds that of b.
# It is taken in one way only (the + at the end), because <a> can also be read letter by letter.
VALUE_MAX = 300
_VALUE = re.compile(r"['\"]?(?P<value>(?:(?i:bearer|basic|token|digest)\s{1,3})?"
                    rf"(?:<[^<>'\"]{{0,62}}>|\{{[^{{}}'\"]{{0,62}}\}}|[^\s'\"&;,]){{1,{VALUE_MAX}}}+)")
_FLAG = re.compile(r"--?[A-Za-z][\w.-]*")
_IMAGE_TAG = re.compile(r"v?\d+\.\d[\w.-]*|latest")
_BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s{1,3}(?P<value>[A-Za-z0-9._~+/=-]{8,})")
_INPUT_KEYS = frozenset("choices default description format isRepeated isRequired isSecret name placeholder type value valueHint "
                        "variables".split())
_BESIDE = re.compile(r"[A-Za-z-]{0,20}[ :=]{0,2}")  # what may stand before a secret variable: "Bearer {token}"


def _names_secret(name: str, words: bool = True) -> bool:
    """Whether a value with this name is a secret. Without `words` only the plain names count, for a place where "key" or
    "auth" can be anything."""
    parts = [part.lower() for part in _WORDS.findall(name)]
    if not parts or parts[-1] in _ABOUT_WORDS or _ABOUT.search(name) or (parts[0] in _SWITCHES and name.startswith("-")):
        return False
    if parts[-1] in ("id", "ids") and parts[-2:-1] != ["secret"]:  # CLIENT_ID, KMS_KEY_ID; a "secret id" is a secret itself
        return False
    if _SECRET.search(name):
        return True
    return words and any(part in _SECRET_WORDS and not (part in ("key", "keys") and i and parts[i - 1] in _PLAIN_KEYS)
                         for i, part in enumerate(parts))


def _holds(value: str, name: str = "") -> bool:
    """Whether a value in the place of a secret can be one: anything but nothing, a placeholder, a mode or a file. With a
    `name` that says so, a count (MAX_TOKEN) and a known way to sign in (--auth google) are none either."""
    rest = _SCHEME.sub("", value.strip(), count=1).strip()
    parts = [part.lower() for part in _WORDS.findall(name)]
    if not _COUNTS.isdisjoint(parts) and re.fullmatch(r"[0-9]{1,9}", rest):
        return False
    if parts[-1:] == ["auth"] and rest.lower() in _METHODS:
        return False
    return not (not rest or rest.lower() in _MODES or _FILL_IN.fullmatch(rest) or (_FILE.fullmatch(rest) and not _random(rest)))


def _random(text: str) -> bool:
    """Whether a part of the text looks random: long, with digits and both cases, or a long row of hex digits."""
    return any(re.fullmatch(r"[0-9a-fA-F]{32,}", part) or (
        len(part) >= 16 and re.search(r"\d", part) and re.search(r"[a-z]", part) and re.search(r"[A-Z]", part)
        and len(re.findall(r"[A-Z]?[a-z]+|[A-Z]+|\d+", part)) > len(part) / 3)
        for part in re.split(r"[^A-Za-z0-9]", text))


class Invalid(ValueError):
    """A server.json that cannot be used. The message is safe to show: a place and a rule, never a value."""


@functools.cache
def _validator() -> Draft7Validator:
    return Draft7Validator(json.loads(resources.files(__package__).joinpath("server.schema.json").read_text("utf-8")))


def write(data: object) -> str:
    """The one form a server.json is stored in, so two versions differ only where their content does."""
    if not isinstance(data, dict):
        raise Invalid("must be a JSON object")
    _check_depth(data)
    try:
        return json.dumps({"$schema": SCHEMA_URL} | data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    except (ValueError, TypeError, RecursionError):
        raise Invalid("cannot be written as JSON") from None


def read(text: str) -> dict:
    """The object in a server.json that passed check(); Invalid for anything else."""
    def once(pairs: list[tuple[str, object]]) -> dict:
        found = dict(pairs)
        if len(found) != len(pairs):  # programs differ in which one they take
            raise Invalid("holds a key twice in one object")
        return found

    def number(_: str) -> object:
        raise Invalid("holds a number that JSON does not have")

    try:
        data = json.loads(text, object_pairs_hook=once, parse_constant=number)
        check(data)
    except Invalid:
        raise
    except (ValueError, RecursionError):
        raise Invalid("is not JSON that can be read") from None
    return data


def _check_depth(data: dict) -> None:
    """A place names every object around it, so without a limit the work grows with the size times the depth."""
    level: list[object] = [data]
    for _ in range(DEPTH_MAX):
        level = [value for node in level if isinstance(node, (dict, list))
                 for value in (node.values() if isinstance(node, dict) else node)]
        if not level:
            return
    raise Invalid(f"holds objects or lists inside each other, more than {DEPTH_MAX} deep")


def _walk(node: object, path: str = "", name: str = "") -> Iterator[tuple[str, str, object]]:
    """Every value in the document: where it is, the key it has in its object, and the value."""
    yield path, name, node
    if isinstance(node, dict):
        for key, value in node.items():
            shown = key if _KEY.fullmatch(key) else "(odd key)"
            yield from _walk(value, f"{path}.{shown}" if path else shown, key)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk(value, f"{path}[{i}]")


def strings(data: dict) -> Iterator[tuple[str, str]]:
    """Every text in the document, keys too, with its place: what a check on the file's lines sees escaped."""
    for path, _, node in _walk(data):
        if isinstance(node, str):
            yield path, node
        elif isinstance(node, dict):
            yield from ((path or "the top", key) for key in node)


def check(data: object) -> None:
    """Invalid when this is no server.json that a program can use to connect, or when it holds a secret."""
    if not isinstance(data, dict):
        raise Invalid("must be a JSON object")
    _check_depth(data)
    if data.get("$schema", SCHEMA_URL) != SCHEMA_URL:
        raise Invalid(f"$schema must be {SCHEMA_URL}, the version Commonbook checks")
    errors = sorted(_validator().iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        raise Invalid(_why(errors[0]))
    for path, text in strings(data):
        if _BREAKS.search(text):
            raise Invalid(f"{path} holds a line break or control character")
    if not _NAME.fullmatch(data["name"]):
        raise Invalid("name must be namespace/name, for example com.example/tickets, each part starting and ending with "
                      "a letter or digit")
    _check_version("version", data["version"])
    if not data["description"].strip() or not data.get("title", "x").strip():
        raise Invalid("description and title cannot be only spaces")
    for path, url, schemes in [("websiteUrl", data.get("websiteUrl"), ("https",)),
                               ("repository.url", data.get("repository", {}).get("url"), ("https", "http")),
                               *((f"icons[{i}].src", icon["src"], ("https",)) for i, icon in enumerate(data.get("icons", [])))]:
        if url is not None:
            _check_url(path, url, schemes)
    remotes, packages = data.get("remotes", []), data.get("packages", [])
    if not remotes and not packages:
        raise Invalid("needs at least one entry in remotes or packages: without one no program can connect")
    for i, remote in enumerate(remotes):
        _check_url(f"remotes[{i}].url", remote["url"], variables=remote.get("variables", {}), connects=True)
    for i, package in enumerate(packages):
        _check_package(f"packages[{i}]", package)
    for path, name, node in _walk(data):
        about = path.startswith("_meta")
        if isinstance(node, str):
            if _names_secret(name, words=False) and _holds(node, name):
                raise Invalid(f"{path} has the name of a secret and holds a value; leave it out")
            if not about and name not in ("description", "title"):
                _check_text(path, node)
        if not isinstance(node, dict) or not path:
            continue
        if node.keys() & ({"value", "default", "choices", "isSecret"} | (set() if about else {"name", "valueHint"})):
            _check_input(path, next((v for v in (node.get("name"), node.get("valueHint")) if isinstance(v, str)), name), node)
        for key, variable in _variables(node).items():
            where = f"{path}.variables.{_key(key)}"
            if "variables" in variable:
                raise Invalid(f"{where} has variables of its own, which the format does not have")
            _check_input(where, key, variable)


def _key(name: str) -> str:
    return name if _KEY.fullmatch(name) else "(odd key)"


def _place(error: ValidationError) -> str:
    path = ""
    for part in error.absolute_path:
        path += f"[{part}]" if isinstance(part, int) else f"{'.' if path else ''}{part if _KEY.fullmatch(part) else '(odd key)'}"
    return path or "the file"


def _why(error: ValidationError) -> str:
    """The place and the broken rule of the schema. Of the forms that a transport or argument may have, the one its type
    names counts."""
    while error.validator == "anyOf" and error.context:
        forms: dict[object, list[ValidationError]] = {}
        for inner in error.context:
            forms.setdefault(inner.schema_path[0], []).append(inner)
        wrong = {key: [e for e in found if e.validator == "enum" and list(e.path)[-1:] == ["type"]]
                 for key, found in forms.items()}
        fitting = [found for key, found in forms.items() if not wrong[key]]
        if not fitting:
            allowed = sorted({v for found in wrong.values() for v in found[0].validator_value})
            return f"{_place(next(iter(wrong.values()))[0])} must be one of: {', '.join(allowed)}"
        if all(found[0].validator == "required" for found in fitting):
            missing = dict.fromkeys(k for found in fitting for k in _missing(found[0]))
            return f"{_place(fitting[0][0])} needs {' or '.join(missing)}"
        error = fitting[0][0]
    rule, value = error.validator, error.validator_value
    says = {"required": lambda: f"needs {', '.join(_missing(error))}",
            "type": lambda: f"must be of type {value}",
            "enum": lambda: f"must be one of: {', '.join(value)}",
            "maxLength": lambda: f"must be at most {value} characters",
            "minLength": lambda: f"must be at least {value} characters",
            "not": lambda: "must be one exact version, not latest"}.get(str(rule))
    return f"{_place(error)} {says() if says else 'does not have the form that the official schema asks for'}"


def _missing(error: ValidationError) -> list[str]:
    return [key for key in error.validator_value if key not in error.instance]


def _check_version(path: str, version: str) -> None:
    if version == "latest" or not version.strip() or _RANGE.fullmatch(version):
        raise Invalid(f"{path} must be one exact version, not latest or a range")


def _check_url(path: str, url: str, schemes: tuple[str, ...] = ("https", "http"),
               variables: Mapping[str, dict] = MappingProxyType({}), connects: bool = False) -> None:
    """An absolute web address without a user, password or other secret in it. A {variable} in it must be one of
    `variables`. An address that a program `connects` to has no part that looks random: such a part often gives access."""
    if any(name not in variables for name in _TEMPLATE.findall(url)):
        raise Invalid(f"{path} uses a variable that is not declared")
    plain = _TEMPLATE.sub("1", url)
    try:
        parsed = urllib.parse.urlsplit(plain)
        usable = parsed.scheme in schemes and bool(parsed.hostname) and parsed.port != 0
        whole = urllib.parse.urlsplit(url)
        fields = [*urllib.parse.parse_qsl(whole.query), *urllib.parse.parse_qsl(whole.fragment)]
    except ValueError:
        usable = False
    if not usable or not plain.isascii() or re.search(r"[\s\"'<>\\{}|^`]", plain):
        raise Invalid(f"{path} must be a complete {' or '.join(schemes)} address")
    if "@" in parsed.netloc:
        raise Invalid(f"{path} holds a user name or password; leave it out")
    named = []
    for key, value in fields:
        if _names_secret(key):
            if _holds(value, key):
                raise Invalid(f"{path} holds a secret in its query; use a variable with isSecret")
            named.append(value)
    _check_named(path, named, variables)
    parts = [urllib.parse.unquote(whole.path), whole.fragment, *(v for _, v in fields)]
    parts += [text for variable in variables.values() for text in _texts(variable, "value", "default", "choices")]
    if connects and any(map(_random, parts)):
        raise Invalid(f"{path} has a part that looks like a secret; put a variable such as {{key}} there and declare it "
                      "with isSecret")


def _check_package(path: str, package: dict) -> None:
    kind, identifier, version = package["registryType"], package["identifier"], package.get("version")
    if not identifier or re.search(r"\s", identifier) or any(part in (".", "..") for part in identifier.split("/")):
        raise Invalid(f"{path}.identifier must be the name or address of a package, without spaces")
    if version is not None:
        _check_version(f"{path}.version", version)
    elif kind in NEEDS_VERSION:
        raise Invalid(f"{path} needs version, one exact version")
    if kind == "oci" and (version is not None or "registryBaseUrl" in package or not _OCI.fullmatch(identifier)):
        raise Invalid(f"{path}.identifier must be the whole image name with its tag (not latest) or sha256 digest, for "
                      "example ghcr.io/example/tickets:1.0.0, without version and registryBaseUrl")
    if kind == "mcpb":
        _check_url(f"{path}.identifier", identifier, ("https",))
        if "fileSha256" not in package:
            raise Invalid(f"{path} needs fileSha256 for an mcpb package")
    if "registryBaseUrl" in package:
        _check_url(f"{path}.registryBaseUrl", package["registryBaseUrl"])
    arguments = [(f"{path}.{field}[{i}]", argument) for field in ("runtimeArguments", "packageArguments")
                 for i, argument in enumerate(package.get(field, []))]
    for where, argument in arguments:
        name = argument.get("name", "")
        if argument["type"] != "named":
            continue
        if not name or re.search(r"[<>\s$]", name):
            raise Invalid(f"{where}.name must be only the name of the argument, for example --port")
        if any(argument.get(field, "").startswith(name) for field in ("value", "default")):
            raise Invalid(f"{where} repeats its name in its value")
    for field in ("runtimeArguments", "packageArguments"):
        _check_order(f"{path}.{field}", package.get(field, []))
    transport = package["transport"]
    if transport["type"] == "stdio":
        if transport.get("url"):
            raise Invalid(f"{path}.transport has a url, which stdio does not use")
        return
    known = {i["name"]: i for i in package.get("environmentVariables", [])}
    known |= {name: argument for _, argument in arguments for key in ("name", "valueHint")
              if isinstance(name := argument.get(key), str)}
    _check_url(f"{path}.transport.url", transport["url"], variables=known, connects=True)


def _check_order(path: str, arguments: list[dict]) -> None:
    """The argument after "--token" is its value, also when the two are entries of their own."""
    flag = ""
    for i, argument in enumerate(arguments):
        value = argument.get("value") or ""
        if argument["type"] == "named":
            flag = argument["name"] if not value and argument.get("isSecret") is not True else ""
        elif flag and not _FLAG.fullmatch(value):
            _check_input(f"{path}[{i}]", flag, argument, secret=True)
            flag = ""
        else:
            flag = value if _FLAG.fullmatch(value) else ""
        flag = flag if _names_secret(flag) else ""


def _variables(node: dict) -> dict[str, dict]:
    found = node.get("variables")
    return {k: v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def _check_named(path: str, values: Iterable[str], variables: Mapping[str, dict]) -> None:
    """The variables in values that by their name are secrets are secrets too, or stand beside one. What a variable holds is
    read once, however many values use it."""
    used: dict[str, dict] = {}
    for value in values:
        here = {name: variables[name] for name in _TEMPLATE.findall(value) if name in variables}
        if here and not any(variable.get("isSecret") is True for variable in here.values()):
            raise Invalid(f"{path} puts a variable in the place of a secret; set isSecret to true on {_key(next(iter(here)))}")
        used |= here
    for name, variable in used.items():
        for text in _texts(variable, "value", "default", "choices"):
            if _holds(text) and re.search(r"\d", text):
                raise Invalid(f"{path}: the variable {_key(name)} is part of a secret and holds a value; leave out value, "
                              "default and choices")


def _texts(node: dict, *keys: str) -> Iterator[str]:
    """The texts under these keys of an input, those of a list too."""
    for key in keys:
        value = node.get(key)
        yield from (text for text in (value if isinstance(value, list) else [value]) if isinstance(text, str))


def _check_text(path: str, text: str) -> list[str]:
    """A text that a program uses, such as an argument, holds no secret under a name inside it: --token=x, X_TOKEN=x,
    X-Api-Key: x, Bearer x. Gives what does stand in the place of a secret, for _check_named()."""
    named = []
    for m in _PAIR.finditer(text):
        name, sign = m.group("name"), m.group("sign")
        if not (sign or name.startswith("-")) or not _names_secret(name):
            continue
        start = m.end() + text.startswith(("'", '"'), m.end())  # its first character says enough in most cases, so look there first
        if text.startswith(("{", "["), start) and not _FILL_IN.match(text, start):
            continue
        if sign == ":" and (text.startswith("/", start) or text[max(m.start() - 1, 0)] in "/@"):
            continue  # a folder in a container, a host with its port
        if not sign and text.startswith("-", start):
            continue  # after a gap, the next flag is no value
        found = _VALUE.match(text, m.end())
        if found is None or (sign == ":" and _IMAGE_TAG.fullmatch(found.group("value"))):
            continue
        value = found.group("value")
        if len(value) >= VALUE_MAX or _holds(value, name):
            raise Invalid(f"{path} holds a secret; let the user give it: use a variable such as {{token}} and declare it "
                          f"with isSecret{NOT_SECRET}")
        named.append(value)
    if any(re.search(r"\d", m.group("value")) and not _FILL_IN.fullmatch(m.group("value")) for m in _BEARER.finditer(text)):
        raise Invalid(f"{path} holds a bearer token or password; use a variable such as {{token}} and declare it with isSecret")
    return named


def _check_input(path: str, name: str, node: dict, secret: bool = False) -> None:
    """The rule for secrets, for everything the user is asked for or that is sent: a header, an environment variable, an
    argument, a variable. `secret` when its place says that it is one, as after "--token"."""
    if len(name) > NAME_MAX:
        raise Invalid(f"{path} has a name of more than {NAME_MAX} characters")
    variables = _variables(node)
    _check_named(path, [v for text in _texts(node, "value", "default", "choices", "placeholder") for v in _check_text(path, text)],
                 variables)
    looks = secret or _names_secret(name)
    if not looks and node.get("isSecret") is not True:
        return
    if node.keys() - _INPUT_KEYS:
        raise Invalid(f"{path} is a secret and has a key that the format does not have; leave that key out")
    value = node.get("value") or ""
    used = _TEMPLATE.findall(value) if isinstance(value, str) else []
    asked = (bool(used) and all(v in variables for v in used) and any(variables[v].get("isSecret") is True for v in used)
             and _BESIDE.fullmatch(_TEMPLATE.sub("", value)) is not None)
    meant = "" if node.get("isSecret") is True else name  # who says that it is a secret means more than a count or a method
    if any(_holds(text, meant) for text in _texts(node, *(() if asked else ("value",)), "default", "choices")):
        raise Invalid(f"{path} is a secret, or has the name of one, and holds a value; leave out value, default and choices and "
                      "set isSecret, so the user is asked for it (or use a value such as \"Bearer {token}\" with token in its "
                      f"variables, with isSecret){NOT_SECRET}")
    _check_named(path, [value] if isinstance(value, str) else [], variables)
    for text in _texts(node, "placeholder"):
        if _holds(text) and (not _GUIDANCE.search(text) or any(
                re.search(r"\d", word) and not _FILL_IN.fullmatch(word) for word in re.findall(r"\S{8,}", text))):
            raise Invalid(f"{path} is a secret and its placeholder can be a real one; use a text such as <your token>")
    if any(_random(text) for text in _texts(node, "description")):
        raise Invalid(f"{path} is a secret and its description has a part that looks like one")
    if looks and not value and not node.keys() & {"default", "choices", "isSecret"}:
        raise Invalid(f"{path} has the name of a secret; set isSecret to true, or to false when it is none")
    if secret and not value and node.get("isSecret") is not True:
        raise Invalid(f"{path} is the value of a secret; set isSecret to true")


# ---------- for the administrator ----------
_NAMES = re.compile(r"(?i)(?:name|title|label|publisher|author|owner)$|^name")


def _other_names(data: dict) -> list[str]:
    """The names beside `name` that a program can show for this server. VS Code takes the displayName that a publisher put
    under _meta before the title, so those come first."""
    found = [f"Title: {data['title']}"] if "title" in data else []
    others = [(path, name, text) for path, name, text in _walk(data.get("_meta", {}), "_meta")
              if isinstance(text, str) and _NAMES.search(name)]
    others.sort(key=lambda other: not other[1].lower().endswith("displayname"))
    return found + [f"Other name, which a program can show instead ({path}): {text}" for path, _, text in others]


def summary(data: dict) -> list[str]:
    """What a checked server.json makes a program do, one line per fact, for a person who does not read JSON."""
    lines = [f"Server name: {data['name']}, version {data['version']}"]
    lines += _other_names(data)
    for remote in data.get("remotes", []):
        lines.append(f"Connects to {remote['url']} ({remote['type']})")
        lines += _inputs("Header", remote.get("headers", []))
        lines += _inputs("Variable in the address", [v | {"name": k} for k, v in remote.get("variables", {}).items()])
    for package in data.get("packages", []):
        version = f", version {package['version']}" if "version" in package else ""
        source = f" from {package['registryBaseUrl']}" if "registryBaseUrl" in package else ""
        transport = package["transport"]
        remote = transport["type"] != "stdio"
        where = f" at {transport['url']}" if remote else ""
        lines.append(f"Installs and runs the {package['registryType']} package {package['identifier']}{version}{source} on the "
                     f"user's machine ({transport['type']}{where})")
        if "runtimeHint" in package:
            lines.append(f"Runs it with {package['runtimeHint']}")
        for field, label in (("runtimeArguments", "Argument for the runtime"), ("packageArguments", "Argument")):
            lines += _inputs(label, package.get(field, []))
        lines += _inputs("Environment variable", package.get("environmentVariables", []))
        lines += _inputs("Header", transport.get("headers", [])) if remote else []
    return lines


def _short(name: str) -> str:
    return name if len(name) <= 80 else name[:80] + "..."


def _inputs(label: str, inputs: list[dict]) -> list[str]:
    lines = []
    for given in inputs:
        name = given.get("name") or given.get("valueHint") or ""
        what = f"{label} {name}".rstrip()
        value = given.get("value")
        if value is not None:
            lines.append(f"{what}: {value}")
        else:
            notes = [note for key, note in (("isSecret", "secret"), ("isRequired", "required")) if given.get(key) is True]
            notes += [f"default {given['default']}"] if given.get("default") else []
            lines.append(f"{what}: the user is asked for it" + (f" ({', '.join(notes)})" if notes else ""))
        owner = _short(str(name)) or label.lower()  # it is repeated for every variable
        lines += _inputs(f"Variable of {owner}:", [v | {"name": k} for k, v in given.get("variables", {}).items()])
    return lines
