import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

CLASSIFIER = Path(__file__).with_name("postgres_parity_release.py").resolve()
RELEASE_FILES = {
    "api/pyproject.toml": '[project]\nversion = "2.18.0"\ndependencies = ["sqlalchemy"]\n',
    "api/brain/__init__.py": '__version__ = "2.18.0"\n',
    "api/brain/main.py": (
        'app = FastAPI(\n    description="A local-first governed knowledge workspace.",\n'
        '    version="2.18.0",\n    lifespan=lifespan,\n)\n'
    ),
    "sdks/python/pyproject.toml": '[project]\nversion = "2.18.0"\n',
    "sdks/python/openbrain/__init__.py": '__version__ = "2.18.0"\n',
    "sdks/python/openbrain/cli.py": """f"{bold('Open Intelligence Brain')} v2.18.0: ..."\n""",
    "sdks/python/openbrain/client.py": '    "User-Agent": "openbrain-python-sdk/2.18.0",\n' * 2,
    "sdks/typescript/package.json": (
        '{\n  "name": "@openbrain/sdk",\n  "version": "2.18.0",\n  "type": "module"\n}\n'
    ),
    "sdks/typescript/package-lock.json": (
        '{\n  "name": "@openbrain/sdk",\n  "version": "2.18.0",\n  "packages": {\n'
        '    "": {\n      "name": "@openbrain/sdk",\n      "version": "2.18.0",\n'
        '      "license": "Apache-2.0"\n    }\n  }\n}\n'
    ),
    ".github/workflows/oracle-deploy.yml": (
        "      version:\n        description: Version from deploy/oracle-vm/releases.tsv\n"
        "        required: true\n        type: string\n        default: v2.18.0\n"
    ),
    "deploy/oracle-vm/README.md": (
        "The reviewed release manifest currently pins v2.18.0 to the release snapshot with\n"
        "195 paths. Validate it locally without SSH:\n"
        "bash deploy/oracle-vm/release.sh v2.18.0 --dry-run\n"
    ),
}


class ReleaseClassifierTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "-q")
        for path, content in RELEASE_FILES.items():
            self.write(path, content)
        self.write("CHANGELOG.md", "# Changelog\n")
        self.write("deploy/oracle-vm/releases.tsv", f"v2.18.0  {'a' * 40}  195\n")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True)

    def write(self, path, content):
        path = self.repo / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self):
        self.git("add", "-A")
        self.git(
            "-c", "user.name=CI", "-c", "user.email=ci@example.com", "commit", "-qm", "Fixture"
        )

    def classify(self):
        return subprocess.check_output(
            [sys.executable, CLASSIFIER, self.base], cwd=self.repo, text=True
        ).strip()

    def bump(self):
        self.write(
            "api/pyproject.toml", RELEASE_FILES["api/pyproject.toml"].replace("2.18", "2.19")
        )

    def test_release_only(self):
        for path, content in RELEASE_FILES.items():
            self.write(path, content.replace("2.18.0", "2.19.0").replace("195 paths", "196 paths"))
        self.write("CHANGELOG.md", "# Changelog\n\n## 2.19.0\n")
        self.write(
            "deploy/oracle-vm/releases.tsv", f"v2.18.0  {'a' * 40}  195\nv2.19.0  {'b' * 40}  196\n"
        )
        self.commit()
        self.assertEqual(self.classify(), "true")

    def test_code_change_alongside_release(self):
        self.bump()
        self.write("api/brain/database.py", "engine = None\n")
        self.commit()
        self.assertEqual(self.classify(), "false")

    def test_dependency_change_in_version_file(self):
        self.write(
            "api/pyproject.toml",
            RELEASE_FILES["api/pyproject.toml"]
            .replace("2.18", "2.19")
            .replace("sqlalchemy", "mcp"),
        )
        self.commit()
        self.assertEqual(self.classify(), "false")

    def test_deploy_workflow_change_alongside_release(self):
        self.bump()
        self.write(
            ".github/workflows/oracle-deploy.yml",
            RELEASE_FILES[".github/workflows/oracle-deploy.yml"]
            .replace("2.18", "2.19")
            .replace("type: string", "type: boolean"),
        )
        self.commit()
        self.assertEqual(self.classify(), "false")

    def test_version_like_change_in_code(self):
        self.bump()
        self.write(
            "api/brain/main.py",
            RELEASE_FILES["api/brain/main.py"]
            .replace("2.18", "2.19")
            .replace("lifespan,", "None,"),
        )
        self.commit()
        self.assertEqual(self.classify(), "false")

    def test_file_mode_change_alongside_release(self):
        self.bump()
        (self.repo / "CHANGELOG.md").chmod(0o755)
        self.commit()
        self.assertEqual(self.classify(), "false")

    def test_changelog_only(self):
        self.write("CHANGELOG.md", "# Changelog\n\nUnreleased notes\n")
        self.commit()
        self.assertEqual(self.classify(), "false")
