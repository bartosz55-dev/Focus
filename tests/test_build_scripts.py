import _sandbox  # noqa: F401  (keeps tests out of the real home folder)
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import scenepack_generator_backend as backend

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(sys.platform == "darwin", "Mac apps are only built on a Mac")
class FinishMacAppTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.app = self.folder / "Focus.app"
        self.programs, self.resources = (self.app / "Contents" / name / "PySide6" for name in ("Frameworks", "Resources"))
        self.info = {"CFBundleExecutable": "Focus", "CFBundleIdentifier": "com.focus.app",
                     "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "0.0.0"}
        self.add_program(self.app / "Contents" / "MacOS" / "Focus")
        (self.app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(self.info))

    @staticmethod
    def add_program(path):
        path.parent.mkdir(parents=True)
        shutil.copy("/usr/bin/true", path)

    def run_script(self):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "finish_mac_app.py"), str(self.app)],
                              capture_output=True, text=True)

    def finish_and_download(self):
        """Returns the app the way people get it: out of a zip file made like the one in the GitHub workflow."""
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        subprocess.run(["zip", "-qry", "Focus.zip", "Focus.app"], cwd=self.folder, check=True)
        subprocess.run(["unzip", "-q", "Focus.zip", "-d", "downloaded"], cwd=self.folder, check=True)
        app = self.folder / "downloaded" / "Focus.app"
        check = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        return app

    def test_app_gets_the_engine_version(self):
        """PyInstaller leaves 0.0.0 in Info.plist, and changing the file breaks the signature."""
        app = self.finish_and_download()
        version = backend.APP_VERSION.removeprefix("v")
        self.assertEqual(plistlib.loads((app / "Contents" / "Info.plist").read_bytes()),
                         {**self.info, "CFBundleShortVersionString": version, "CFBundleVersion": version})

    def test_qt_developer_tools_do_not_stop_the_signature(self):
        """The layout PyInstaller gives Qt Assistant. codesign gives up on it, and v2.4.6 was published unsigned."""
        self.add_program(self.programs / "Assistant__dot__app" / "Contents" / "MacOS" / "Assistant")
        (self.programs / "Assistant.app").symlink_to("Assistant__dot__app")
        tool = self.resources / "Assistant.app" / "Contents"
        tool.mkdir(parents=True)
        (tool / "Info.plist").write_bytes(plistlib.dumps({**self.info, "CFBundleExecutable": "Assistant"}))
        (tool / "MacOS").symlink_to("../../../../Frameworks/PySide6/Assistant.app/Contents/MacOS")
        (self.programs / "Assistant__dot__app" / "Contents" / "Info.plist").symlink_to(
            "../../../../Resources/PySide6/Assistant.app/Contents/Info.plist")
        (self.resources / "QtWidgets.pyi").write_text("kept")

        app = self.finish_and_download()
        self.assertEqual([p.name for p in app.glob("Contents/*/PySide6/*")], ["QtWidgets.pyi"])

    def test_qt_object_files_do_not_break_the_signature_in_the_zip(self):
        """Their signature is kept in extended attributes, which the zip file loses."""
        module = Path("Qt", "qml", "Qt", "labs", "assetdownloader")
        objects = self.programs / module / "objects-RelWithDebInfo"
        objects.mkdir(parents=True)
        (objects / "init.cpp.o").write_text("object file")
        (self.resources / module).mkdir(parents=True)
        (self.resources / module / "qmldir").write_text("kept")
        (self.resources / module / objects.name).symlink_to(
            f"../../../../../../../Frameworks/PySide6/{module}/{objects.name}")

        app = self.finish_and_download()
        self.assertEqual([p.name for p in app.glob(f"Contents/*/PySide6/{module}/*")], ["qmldir"])

    def test_build_stops_when_the_signature_would_not_survive_the_zip(self):
        stray = self.app / "Contents" / "Frameworks" / "stray.txt"
        stray.parent.mkdir()
        stray.write_text("codesign signs such a file in its extended attributes")
        self.assertNotEqual(self.run_script().returncode, 0)


if __name__ == "__main__":
    unittest.main()
