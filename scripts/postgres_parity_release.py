import re
import subprocess
import sys

API_PACKAGE = "api/pyproject.toml"
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
PROJECT_VERSION = rf'(?m)^version = "({VERSION})"$'
PACKAGE_VERSION_LINE = r'^version = "{version}"$'
INIT_VERSION_LINE = r'^__version__ = "{version}"$'
VERSION_FIELDS = {
    API_PACKAGE: (PACKAGE_VERSION_LINE,),
    "api/brain/__init__.py": (INIT_VERSION_LINE,),
    "api/brain/main.py": (
        r'(?<=^    description="A local-first governed knowledge workspace\.",\n)'
        r'^    version="{version}",$',
    ),
    "sdks/python/pyproject.toml": (PACKAGE_VERSION_LINE,),
    "sdks/python/openbrain/__init__.py": (INIT_VERSION_LINE,),
    "sdks/python/openbrain/cli.py": (r"(?<=Open Intelligence Brain'\)\}} v){version}(?=:)",),
    "sdks/python/openbrain/client.py": (
        r'(?<="User-Agent": "openbrain-python-sdk/){version}(?=",)',
    ),
    "sdks/typescript/package.json": (
        r'(?<=^  "name": "@openbrain/sdk",\n)^  "version": "{version}",$',
    ),
    "sdks/typescript/package-lock.json": (
        r'(?<=^  "name": "@openbrain/sdk",\n)^  "version": "{version}",$',
        r'(?<=^    "": \{{\n      "name": "@openbrain/sdk",\n)^      "version": "{version}",$',
    ),
    ".github/workflows/oracle-deploy.yml": (
        r"(?<=^      version:\n        description: Version from deploy/oracle-vm/releases\.tsv\n"
        r"        required: true\n        type: string\n)^        default: v{version}$",
    ),
}
CHANGELOG = "CHANGELOG.md"
MANIFEST = "deploy/oracle-vm/releases.tsv"
ORACLE_README = "deploy/oracle-vm/README.md"
README_FIELDS = (
    r"(?<=^The reviewed release manifest currently pins v){version}"
    r"(?= to the release snapshot with\n[0-9]+ paths\. Validate it locally without SSH:$)",
    r"^[0-9]+(?= paths\. Validate it locally without SSH:$)",
    r"(?<=^bash deploy/oracle-vm/release\.sh v){version}(?= --dry-run$)",
)


def git(*args):
    return subprocess.check_output(["git", *args])


def file_at(revision, path):
    return git("show", f"{revision}:{path}").decode()


def normalize_readme(content, version):
    for pattern in README_FIELDS:
        content = re.sub(
            pattern.format(version=re.escape(version)), "<release value>", content, flags=re.M
        )
    return content


def metadata_change(path, before, after, old_version, new_version):
    if path == CHANGELOG:
        return True
    if path == MANIFEST:
        return (
            after.startswith(before)
            and re.fullmatch(
                rf"v{re.escape(new_version)}[ \t]+[0-9a-f]{{40}}[ \t]+[1-9][0-9]*\n",
                after[len(before) :],
            )
            is not None
        )
    if path == ORACLE_README:
        return normalize_readme(before, old_version) == normalize_readme(after, new_version)
    for pattern in VERSION_FIELDS.get(path, ()):
        before = re.sub(
            pattern.format(version=re.escape(old_version)),
            lambda match: match[0].replace(old_version, new_version),
            before,
            flags=re.M,
        )
    return before == after


def release_only(base, head="HEAD"):
    changes = git("diff", "--raw", "-z", "--no-renames", base, head, "--").split(b"\0")[:-1]
    paths = []
    for status, path in zip(changes[::2], changes[1::2], strict=True):
        old_mode, new_mode, _, _, kind = status[1:].split()
        if old_mode != b"100644" or new_mode != b"100644" or kind != b"M":
            return False
        paths.append(path.decode(errors="surrogateescape"))

    if API_PACKAGE not in paths:
        return False
    allowed = VERSION_FIELDS.keys() | {CHANGELOG, MANIFEST, ORACLE_README}
    if not set(paths) <= allowed:
        return False

    try:
        before = re.findall(PROJECT_VERSION, file_at(base, API_PACKAGE))
        after = re.findall(PROJECT_VERSION, file_at(head, API_PACKAGE))
        if len(before) != 1 or len(after) != 1:
            return False
        old_version, new_version = before[0], after[0]
        if tuple(map(int, new_version.split("."))) <= tuple(map(int, old_version.split("."))):
            return False
        return all(
            metadata_change(
                path, file_at(base, path), file_at(head, path), old_version, new_version
            )
            for path in paths
        )
    except UnicodeDecodeError:
        return False


if __name__ == "__main__":
    print("true" if release_only(*sys.argv[1:]) else "false")
