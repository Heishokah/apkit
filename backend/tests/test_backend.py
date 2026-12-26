import base64, io, json, os, shutil, socket, struct, subprocess, sys, tempfile, threading, time, unittest, zipfile, zlib
import importlib.util, re
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

os.environ["APKIT_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402
import pdf_outline  # noqa: E402


def tearDownModule():
    shutil.rmtree(os.environ["APKIT_DATA"], ignore_errors=True)

MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.apkit.base">
    <uses-permission android:name="android.permission.INTERNET" />
    <application>
        <activity android:name=".MainActivity" />
        <activity-alias android:name=".Alias" android:targetActivity=".MainActivity" />
        <provider android:name="x.Provider" android:authorities="com.apkit.base.files" />
    </application>
</manifest>"""


def make_zip(*names):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in names:
            zf.writestr(name, "<h1>x</h1>")
    return buf.getvalue()


class ManifestTests(unittest.TestCase):
    def test_patch(self):
        out = main.patch_manifest(MANIFEST, "com.acme.demo", "@Demo & Co", "2.0.1", "landscape", ["CAMERA"])
        self.assertNotIn("permission.INTERNET", out)
        self.assertIn("permission.CAMERA", out)
        self.assertIn('android:label="\\@Demo &amp; Co"', out)
        self.assertIn('android:name="com.apkit.base.MainActivity"', out)
        self.assertIn('android:authorities="com.acme.demo.files"', out)
        self.assertEqual(out.count("screenOrientation"), 1)
        self.assertIn('android:versionCode="2000001"', out)

    def test_yml(self):
        out = main.patch_apktool_yml("a: 1\nversionInfo:\n  versionCode: '1'\n  versionName: '1'\n", "1.2.3")
        self.assertEqual(out.count("versionInfo"), 1)
        self.assertIn("versionCode: 1002003\n", out)
        self.assertIn("versionName: 1.2.3\n", out)
        self.assertNotIn("'", out)

    def test_paired_permissions_and_companions(self):
        xml = MANIFEST.replace(
            '<uses-permission android:name="android.permission.INTERNET" />',
            '<uses-permission android:name="android.permission.INTERNET" ></uses-permission>\n'
            '    <uses-permission android:name="android.permission.CAMERA">\n    </uses-permission>')
        args = ("com.acme.demo", "Demo", "1.0.0", "portrait")
        out = main.patch_manifest(xml, *args, ["CAMERA", "ACCESS_FINE_LOCATION", "RECORD_AUDIO"])
        self.assertNotIn("permission.INTERNET", out)
        self.assertNotIn("</uses-permission>", out)
        self.assertEqual(out.count("android.permission.CAMERA"), 1)
        for name in ("ACCESS_COARSE_LOCATION", "ACCESS_FINE_LOCATION", "RECORD_AUDIO", "MODIFY_AUDIO_SETTINGS"):
            self.assertIn(f'android.permission.{name}"', out)
        self.assertIn('<uses-feature android:name="android.hardware.camera" android:required="false" />', out)

        # Al desmarcar se retiran también los acompañantes y las features.
        again = main.patch_manifest(out, *args, [])
        self.assertNotIn("<uses-permission", again)
        self.assertNotIn("<uses-feature", again)

    def test_colors(self):
        for xml in ('<color name="statusBarColor">#4D4D8F</color>',
                    "<color translatable='false'  name = 'statusBarColor' > #FF4D4D8F </color >"):
            out, found = main.patch_colors(xml, "#7D7DFF")
            self.assertEqual(found, 1)
            self.assertIn(">#7D7DFF</color", out)


class ToolTests(unittest.TestCase):
    def test_numeric_build_tools_order(self):
        with tempfile.TemporaryDirectory() as sdk:
            for version in ("9.0.0", "34.0.0", "33.0.2"):
                folder = Path(sdk, "build-tools", version)
                folder.mkdir(parents=True)
                (folder / "zipalign.exe").write_bytes(b"x")
            with patch.dict(os.environ, {"ANDROID_HOME": sdk}), patch.object(main.shutil, "which", return_value=None):
                self.assertEqual(Path(main.find_tool("zipalign")).parent.name, "34.0.0")

    def test_java_home_wins_over_path(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "bin").mkdir()
            Path(home, "bin", "javac.exe").write_bytes(b"x")
            with patch.dict(os.environ, {"JAVA_HOME": home}), patch.object(main.shutil, "which", return_value="java8"):
                self.assertEqual(Path(main.find_tool("javac")), Path(home, "bin", "javac.exe"))
                self.assertEqual(main.find_tool("apktool"), "java8")

    def test_passwords_are_masked(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        main.run_command([sys.executable, "-c", "pass", "--ks-pass", "pass:S1", "--key-pass=pass:S2",
                          "-storepass", "S3", "-keypass", "S4", "--out", "visible"], job)
        log = "\n".join(job.logs)
        for secret in ("S1", "S2", "S3", "S4"):
            self.assertNotIn(secret, log)
        self.assertIn("--out visible", log)


class BuildOutputTests(unittest.TestCase):
    def fake_build(self, unsigned_content):
        def fake_run(cmd, job, env=None):
            args = [str(c) for c in cmd]
            if args[1] == "d":
                src = job.dir / "src"
                src.mkdir()
                (src / "AndroidManifest.xml").write_text(MANIFEST, encoding="utf-8")
                (src / "apktool.yml").write_text("version: 3\n", encoding="utf-8")
            elif args[1] == "b" and unsigned_content is not None:
                (job.dir / "unsigned.apk").write_bytes(unsigned_content)

        job = main.Job("html")
        job.dir.mkdir(parents=True)
        cfg = {"package_name": "com.a.b", "app_name": "A", "version": "1.0.0", "orientation": "portrait",
               "permissions": [], "status_bar_color": "", "icon": b""}
        tools = {"tools": {name: name for name in main.REQUIRED_TOOLS}}
        with patch.object(main, "health_report", return_value=tools), patch.object(main, "run_command", fake_run):
            main.build_webview(job, "index.html", b"<h1>x</h1>", cfg)

    def test_apktool_silent_failure(self):
        for content in (None, b""):
            with self.subTest(content=content), self.assertRaisesRegex(main.JobError, "no generó unsigned.apk"):
                self.fake_build(content)


class SourceTests(unittest.TestCase):
    def check(self, data, kind="html", name="x.zip"):
        return main.validate_source(kind, name, data, "com.a.b")["ok"]

    def test_zips(self):
        self.assertTrue(self.check(make_zip("index.html")))
        self.assertTrue(self.check(make_zip("mi-app/index.html", "mi-app/a.js")))
        self.assertFalse(self.check(make_zip("index.html", "../../fuera.txt")))
        self.assertFalse(self.check(b"no es zip"))

    def test_zip_dot_entry(self):
        self.assertFalse(self.check(make_zip("index.html", ".")))

    def test_zip_symlink(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("index.html", "x")
            link = zipfile.ZipInfo("enlace")
            link.external_attr = 0o120777 << 16
            zf.writestr(link, "/etc/passwd")
        self.assertFalse(self.check(buf.getvalue()))

    def test_zip_duplicates(self):
        self.assertFalse(self.check(make_zip("index.html", "a.js", "./a.js")))
        self.assertFalse(self.check(make_zip("index.html", "A.js", "a.js")))
        self.assertFalse(self.check(make_zip("index.html", "a", "a/b.js")))

    def test_zip_forged_size(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("index.html", "A" * 100_000)
        data = bytearray(buf.getvalue())
        for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
            struct.pack_into("<I", data, data.index(signature) + offset, 10)  # file_size falso
        self.assertFalse(self.check(bytes(data)))

    def test_zip_counts_real_bytes(self):
        data = make_zip("index.html")
        with patch.object(main, "MAX_UPLOAD", 100), \
                patch.object(zipfile.ZipFile, "open", return_value=io.BytesIO(b"x" * 501)):
            with self.assertRaisesRegex(main.JobError, "demasiado grande"):
                main.read_zip(data)

    def test_types(self):
        self.assertFalse(self.check(b"hola", "pdf", "a.pdf"))
        self.assertFalse(self.check(b"<p>", "html", "a.exe"))
        self.assertFalse(self.check(b"package Com.X; class A {}", "java", "A.java"))
        self.assertFalse(self.check(b"print(1)", "py", "a.py"))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.server = main.create_server("127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api/"
        mock = patch.object(main, "find_tool", return_value=None)
        mock.start()
        self.addCleanup(mock.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None):
        req = Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=5) as res:
                return res.status, json.load(res)
        except HTTPError as err:
            with err:
                return err.code, json.load(err)

    def build(self, **body):
        status, job = self.call("builds", {"package_name": "com.a.b", **body})
        self.assertEqual(status, 202)
        for _ in range(200):
            _, info = self.call("builds/" + job["id"])
            if info["status"] in ("done", "error"):
                return info
            time.sleep(0.02)
        self.fail("la compilación no terminó")

    def test_missing_tools(self):
        self.assertFalse(self.call("health")[1]["ready"])
        job = self.build(kind="html", code="<h1>Hola</h1>")
        self.assertIn("Faltan componentes", job["error"])
        self.assertEqual(self.call(f"builds/{job['id']}/download")[0], 409)

    def test_unsupported_engines(self):
        body = {"kind": "py", "code": "print(1)", "package_name": "com.a.b"}
        for path in ("builds", "validate"):
            with self.subTest(path):
                self.assertEqual(self.call(path, body), (400, {"detail": "Formato no soportado."}))

    def test_engines_report_missing_components(self):
        pdf = base64.b64encode(b"%PDF-1.4").decode()
        java = "import android.app.Activity; public class A extends Activity {}"
        for body in ({"kind": "pdf", "file_b64": pdf, "filename": "a.pdf"}, {"kind": "java", "code": java}):
            self.assertIn("Faltan componentes", self.build(**body)["error"])

    def test_bad_options(self):
        base = {"kind": "html", "package_name": "com.a.b", "code": "x"}
        not_png = base64.b64encode(b"GIF89a").decode()
        for bad in ({"permissions": None}, {"permissions": 5}, {"permissions": [{}]},
                    {"icon": not_png}, {"status_bar_color": "rojo"}, {"version": "1.2.3.4"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("builds", {**base, **bad})[0], 400)

    def test_content_type_case_and_query(self):
        body = json.dumps({"kind": "html", "package_name": "com.a.b", "code": "<h1>x</h1>"}).encode()
        req = Request(self.url + "validate?x=1", data=body,
                      headers={"Content-Type": "APPLICATION/JSON; charset=utf-8"})
        with urlopen(req, timeout=5) as res:
            self.assertTrue(json.load(res)["ok"])

    def test_unicode_content_length(self):
        for length in ("\u00b2", "\u0661\u0662"):
            with self.subTest(length=length), socket.create_connection(self.server.server_address, timeout=5) as sock:
                encoding = "latin-1" if ord(length[0]) < 256 else "utf-8"
                sock.sendall(b"POST /api/validate HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                             b"Content-Length: " + length.encode(encoding) + b"\r\n\r\n")
                self.assertIn(b" 400 ", sock.makefile("rb").readline())

    def test_permissions_string(self):
        with patch.object(main, "run_job") as run_job:
            status, _ = self.call("builds", {"kind": "html", "package_name": "com.a.b", "code": "x",
                                             "permissions": "INTERNET, CAMERA , RECORD_AUDIO"})
            self.assertEqual(status, 202)
            for _ in range(100):
                if run_job.called:
                    break
                time.sleep(0.01)
            self.assertEqual(run_job.call_args[0][3]["permissions"], ["INTERNET", "CAMERA", "RECORD_AUDIO"])

    def test_health_engines(self):
        health = self.call("health")[1]
        self.assertEqual(health["engines"], {"html": False, "pdf": False, "java": False})
        self.assertEqual(set(health["missing_by_engine"]), {"html", "pdf", "java"})
        self.assertIn("templates", health)

    def finished_job(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        job.apk = job.dir / "a-debug.apk"
        job.apk.write_bytes(b"apk")
        job.status, job.finished = "done", time.time()
        main.JOBS[job.id] = job
        self.addCleanup(main.JOBS.pop, job.id, None)
        return job

    def test_local_server_has_no_download_url(self):
        job = self.finished_job()
        info = self.call("builds/" + job.id)[1]
        self.assertIsNone(info["download_url"])
        self.assertIs(info["apk_available"], True)
        self.assertAlmostEqual(info["expires_at"], job.finished + main.JOB_TTL, places=2)
        with urlopen(self.url + f"builds/{job.id}/download", timeout=5) as res:
            self.assertEqual(res.read(), b"apk")

    def test_expired_job(self):
        job = self.finished_job()
        job.finished -= main.JOB_TTL + 5
        self.assertEqual(self.call("builds/" + job.id)[0], 404)

    def test_bad_requests(self):
        base = {"kind": "html", "package_name": "com.a.b", "code": "x"}
        for bad in ({"package_name": "Com.A"}, {"orientation": "diagonal"}, {"code": ""}, {"version": "v1"}):
            self.assertEqual(self.call("builds", {**base, **bad})[0], 400)


ACTIVITY = b"import android.app.Activity;\npublic class Hola extends Activity {}\n"


def make_cfg(**extra):
    return {"package_name": "com.a.b", "app_name": "A", "version": "1.2.3", "orientation": "portrait",
            "permissions": [], "status_bar_color": "#7D7DFF", "icon": b"", "pdf_mode": "reader", **extra}


class JavaSourceTests(unittest.TestCase):
    def report(self, code, package="com.a.b"):
        return main.validate_source("java", "A.java", code, package)

    def test_rejects_androidx_and_support(self):
        for line in (b"import androidx.core.app.ActivityCompat;", b"import android.support.v7.app.AlertDialog;",
                     b"import static androidx.core.util.Pair.create;"):
            with self.subTest(line=line):
                code = line + b"\n" + ACTIVITY
                self.assertFalse(self.report(code)["ok"])
                job = main.Job("java")
                job.dir.mkdir(parents=True)
                with self.assertRaisesRegex(main.JobError, "AndroidX"):
                    main.java_project(job, code, make_cfg())
                tools = {"tools": {"android.jar": "android.jar"}}
                with patch.object(main, "health_report", return_value=tools), \
                        patch.object(main, "run_command") as run, self.assertRaises(main.JobError):
                    main.build_java(job, "A.java", code, make_cfg())
                run.assert_not_called()

    def test_comments_and_strings_are_ignored(self):
        code = b'// import androidx.a.B;\n/* class Falsa extends Activity */\n' + ACTIVITY.replace(
            b"{}", b'{ String s = "androidx.x class Y {"; char c = \'{\'; }')
        report = self.report(code)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["class_detected"], "Hola")

    def test_main_class_selection(self):
        code = (b"import android.app.Activity;\nclass Util<T extends Object> {}\n"
                b"abstract class Base extends Activity {}\npublic class Principal extends Base {}\n")
        self.assertEqual(self.report(code)["class_detected"], "Principal")
        self.assertFalse(self.report(b"public class Sola {}")["ok"])
        self.assertFalse(self.report(b"class Oculta extends android.app.Activity {}")["ok"])
        self.assertFalse(self.report(b"package com.new.app;\n" + ACTIVITY)["ok"])

    def test_bom_missing_package_and_rename(self):
        job = main.Job("java")
        job.dir.mkdir(parents=True)
        job.source_name = "Otro.java"
        code = "\ufeff/** doc */\n".encode() + ACTIVITY
        project, source, package = main.java_project(job, code, make_cfg())
        self.assertEqual((source.name, package), ("Hola.java", "com.a.b"))
        text = source.read_text(encoding="utf-8")
        self.assertNotIn("\ufeff", text)
        self.assertIn("package com.a.b; import android.app.Activity;", text)
        manifest = (project / "AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('android:name="com.a.b.Hola"', manifest)
        self.assertIn('android:exported="true"', manifest)
        self.assertIn("#7D7DFF", (project / "res/values/colors.xml").read_text(encoding="utf-8"))
        self.assertTrue(any("Hola.java" in line for line in job.logs))


class EngineBuildTests(unittest.TestCase):
    """Compilaciones simuladas: comprueban órdenes y archivos, no sustituyen una compilación real."""

    def setUp(self):
        self.commands = []
        self.tools = {name: name for name in main.JAVA_ENGINE_TOOLS + main.REQUIRED_TOOLS}
        self.tools["android.jar"] = "android.jar"

    def fake_run(self, cmd, job, env=None):
        args = [str(c) for c in cmd]
        self.commands.append(args)
        tool = args[0]
        out = lambda flag: Path(args[args.index(flag) + 1])
        if tool == "apktool" and args[1] == "d":
            src = job.dir / "src"
            (src / "assets").mkdir(parents=True)
            (src / "assets" / "document.pdf").write_bytes(b"plantilla")
            (src / "AndroidManifest.xml").write_text(MANIFEST, encoding="utf-8")
            (src / "apktool.yml").write_text("version: 3.0.3\ndoNotCompress:\n- arsc\n", encoding="utf-8")
        elif tool == "apktool":
            out("-o").write_bytes(b"apk")
        elif tool == "aapt2" and args[1] == "compile":
            out("-o").write_bytes(b"zip")
        elif tool == "aapt2":
            with zipfile.ZipFile(out("-o"), "w") as zf:
                zf.writestr("AndroidManifest.xml", "m")
            r = out("--java") / "com" / "a" / "b" / "R.java"
            r.parent.mkdir(parents=True)
            r.write_text("class R {}", encoding="utf-8")
        elif tool == "javac":
            (out("-d") / "Hola.class").write_bytes(b"c")
        elif tool == "d8":
            for name in ("classes2.dex", "classes.dex"):
                (out("--output") / name).write_bytes(b"dex")
        elif tool == "zipalign":
            shutil.copyfile(args[-2], args[-1])
        elif tool == "apksigner" and args[1] == "sign":
            shutil.copyfile(args[-1], out("--out"))

    def build(self, kind, builder, data, cfg):
        job = main.Job(kind)
        job.dir.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as folder:
            keystore = Path(folder, "debug.keystore")
            keystore.write_bytes(b"k")
            with patch.object(main, "health_report", return_value={"tools": self.tools}), \
                    patch.object(main, "run_command", self.fake_run), \
                    patch.object(main, "KEYSTORE", keystore), \
                    patch.object(main, "javac_target", return_value=["--release", "8"]):
                builder(job, "entrada", data, cfg)
        return job

    def step(self, tool):
        return next(c for c in self.commands if c[0] == tool)

    def test_build_java(self):
        job = self.build("java", main.build_java, ACTIVITY, make_cfg())
        javac = self.step("javac")
        self.assertIn("-proc:none", javac)
        self.assertTrue(any(a.endswith("R.java") for a in javac))
        self.assertEqual([c[0] for c in self.commands],
                         ["aapt2", "aapt2", "javac", "d8", "zipalign", "apksigner", "apksigner"])
        with zipfile.ZipFile(job.apk) as zf:
            self.assertEqual(zf.namelist(), ["AndroidManifest.xml", "classes.dex", "classes2.dex"])
        self.assertEqual(job.stage, 4)

    def test_build_pdf(self):
        job = self.build("pdf", main.build_pdf, b"%PDF-1.4 nuevo", make_cfg(pdf_mode="sections"))
        src = job.dir / "src"
        self.assertEqual((src / "assets/document.pdf").read_bytes(), b"%PDF-1.4 nuevo")
        config = json.loads((src / "assets/pdf_config.json").read_text(encoding="utf-8"))
        self.assertEqual(config, {"mode": "sections", "bookmarks": []})
        yml = (src / "apktool.yml").read_text(encoding="utf-8")
        self.assertIn("doNotCompress:\n- pdf\n- arsc\n", yml)
        self.assertIn("versionCode: 1002003\n", yml)
        self.assertNotIn("'", yml)
        self.assertEqual(job.stage, 4)

    def test_pdf_requires_unsigned_apk(self):
        original = self.fake_run

        def silent_failure(cmd, job, env=None):
            if str(cmd[1]) != "b":
                original(cmd, job, env)

        self.fake_run = silent_failure
        with self.assertRaisesRegex(main.JobError, "no generó unsigned.apk"):
            self.build("pdf", main.build_pdf, b"%PDF-1.4", make_cfg())

    def test_do_not_compress(self):
        for text in ("a: 1\n", "doNotCompress: []\n", "doNotCompress:\n- png\nx: 1\n",
                     "doNotCompress: [] # comentario\nx: 1\n"):
            out = main.ensure_no_compress(text)
            self.assertEqual(out.count("doNotCompress:"), 1)
            self.assertIn("- pdf\n", out)
            self.assertEqual(main.ensure_no_compress(out), out)


class PendingFixTests(unittest.TestCase):
    def test_javac_target_fallback(self):
        for stderr, expected in (("javac 1.8.0_392", ["-source", "8", "-target", "8"]),
                                 ("javac 17.0.2", ["--release", "8"])):
            result = subprocess.CompletedProcess([], 0, stdout="", stderr=stderr)
            with self.subTest(stderr), patch.object(main.subprocess, "run", return_value=result):
                self.assertEqual(main.javac_target("javac"), expected)

    def test_dex_order(self):
        names = [Path(n) for n in ("classes10.dex", "classes2.dex", "classes.dex")]
        self.assertEqual([p.name for p in sorted(names, key=main._dex_key)],
                         ["classes.dex", "classes2.dex", "classes10.dex"])

    def test_version_key(self):
        order = ["35.0.0", "35.0.0-ext10", "35.0.0-RC1", "35.0.0-beta2", "35.0.0 alpha1", "desconocido"]
        for names in (order, ["android-34", "android-34-ext10", "android-Baklava"]):
            paths = [Path(n) for n in reversed(names)]
            self.assertEqual([p.name for p in sorted(paths, key=main._version_key, reverse=True)], names)

    def test_outlines_not_a_dict(self):
        for value in (b"[1 2]", b"(texto)"):
            data = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/Outlines 4 0 R>>endobj\n"
                    b"2 0 obj<</Type/Pages/Kids[]>>endobj\n4 0 obj " + value + b" endobj\n")
            with self.subTest(value):
                # _extract sin el except de extract_bookmarks: no debe lanzar.
                self.assertEqual(pdf_outline._extract(data), [])

    def test_zip_rejects_nul_and_reserved_names(self):
        nul = make_zip("index.html", "aXb.js").replace(b"aXb.js", b"a\x00b.js")
        with self.assertRaises(main.JobError):
            main.zip_members(nul)
        for name in ("CON", "nul", "COM1.txt", "lpt9.tar.gz", "dir/Aux.js", "PRN/a.js"):
            with self.subTest(name), self.assertRaises(main.JobError):
                main.zip_members(make_zip("index.html", name))
        self.assertEqual(len(main.zip_members(make_zip("index.html", "console.js", "com10.js"))), 3)

    def test_inline_do_not_compress(self):
        out = main.ensure_no_compress("doNotCompress: [png]\nx: 1\n")
        self.assertEqual(out, "doNotCompress:\n- png\n- pdf\nx: 1\n")
        self.assertEqual(main.ensure_no_compress("doNotCompress: ['pdf']\n"), "doNotCompress: ['pdf']\n")

    def test_bookmarks_actions_hierarchy_and_corrupt_nodes(self):
        def pdf(kids, extra=b""):
            return (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/Outlines 4 0 R>>endobj\n"
                    b"2 0 obj<</Type/Pages/Kids" + kids + b">>endobj\n3 0 obj<</Type/Page>>endobj\n"
                    b"4 0 obj<</First 5 0 R>>endobj\n"
                    b"5 0 obj<</Title(A)/A<</S/GoTo/D[3 0 R/Fit]>>/First 6 0 R/Next 7 0 R>>endobj\n"
                    b"6 0 obj<</Title(B)/Dest[3 0 R/Fit]>>endobj\n"
                    b"7 0 obj<</Title(C)/Dest[3 0 R/Fit]>>endobj\n" + extra)

        expected = [{"title": t, "page": 1} for t in ("A", "· B", "C")]
        self.assertEqual(main.extract_bookmarks(pdf(b"[3 0 R]")), expected)
        self.assertEqual(main.extract_bookmarks(pdf(b"[99 0 R 8 0 R 3 0 R]", b"8 0 obj(x)endobj\n")), expected)
        self.assertEqual(main.extract_bookmarks(pdf(b" 5")), [])  # /Kids no-lista: sin excepción
        nested = pdf(b"[8 0 R 3 0 R]", b"8 0 obj<</Type/Pages/Kids 7>>endobj\n")
        self.assertEqual(main.extract_bookmarks(nested), expected)


class BuildJavaPackageTests(unittest.TestCase):
    setUp, fake_run = EngineBuildTests.setUp, EngineBuildTests.fake_run
    build, step = EngineBuildTests.build, EngineBuildTests.step

    def test_declared_package_wins(self):
        code = (b"package com.otro.app;\nimport android.app.Activity;\n"
                b"public class Hola extends Activity {}\n")
        job = self.build("java", main.build_java, code, make_cfg())
        self.assertTrue((job.dir / "java_src/java/com/otro/app/Hola.java").is_file())
        manifest = (job.dir / "java_src/AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('package="com.otro.app"', manifest)
        self.assertIn('android:name="com.otro.app.Hola"', manifest)
        self.assertNotIn("android:configChanges", manifest)
        self.assertTrue(any("com.otro.app" in line and "Aviso" in line for line in job.logs))


class HttpFixTests(unittest.TestCase):
    setUp = ApiTests.setUp

    def fetch(self, path, data=None, ctype="application/json"):
        base = self.url[:-len("/api/")]
        try:
            with urlopen(Request(base + path, data=data, headers={"Content-Type": ctype}), timeout=5) as res:
                return res.status, json.load(res)
        except HTTPError as err:
            with err:
                return err.code, json.load(err)

    def test_unknown_route(self):
        self.assertEqual(self.fetch("/favicon.ico"), (404, {"detail": "Ruta no encontrada."}))

    def test_missing_apk_is_gone(self):
        job = main.Job("html")
        job.set(status="done", apk=job.dir / "no.apk")
        main.JOBS[job.id] = job
        self.addCleanup(main.JOBS.pop, job.id, None)
        self.assertIs(self.fetch(f"/api/builds/{job.id}")[1]["apk_available"], False)
        self.assertEqual(self.fetch(f"/api/builds/{job.id}/download")[0], 410)

    def test_exact_content_type(self):
        self.assertEqual(self.fetch("/api/validate", b"{}", "application/json-patch+json")[0], 415)
        self.assertEqual(self.fetch("/api/validate", b"{}", "Application/JSON; charset=utf-8")[0], 400)

    def test_sanitizes_name_and_color(self):
        with patch.object(main, "Job") as job, patch.object(main.threading, "Thread") as thread:
            job.return_value.id = "x"
            self.addCleanup(main.JOBS.pop, "x", None)
            main.create_build({"kind": "html", "code": "<p>", "package_name": "com.a.b",
                                   "app_name": "Mi\r\n\x00\tApp\x7f", "status_bar_color": "  #7D7DFF\n"})
            main.create_build({"kind": "html", "code": "<p>", "package_name": "com.a.b", "app_name": "Mi   App"})
        self.assertEqual(thread.call_args.kwargs["args"][3]["app_name"], "Mi App")
        cfg = thread.call_args_list[0].kwargs["args"][3]
        self.assertEqual((cfg["app_name"], cfg["status_bar_color"]), ("Mi App", "#7D7DFF"))


class BrokenConnectionTests(unittest.TestCase):
    """El cliente cierra la conexión a mitad de petición o de respuesta."""

    def handler(self, path, **attrs):
        handler = main.Handler.__new__(main.Handler)
        handler.path, handler.close_connection = path, False
        handler.command = "GET"
        handler.request_version, handler.requestline = "HTTP/1.1", "GET " + path
        handler.client_address = ("127.0.0.1", 1)
        handler.server = MagicMock(server_address=("127.0.0.1", 8000))
        handler.log_message = handler.log_error = MagicMock()
        handler.wfile = io.BytesIO()
        handler.__dict__.update(attrs)
        if "headers" not in attrs or isinstance(attrs["headers"], dict):
            message = Message()
            for key, value in attrs.get("headers", {}).items():
                message[key] = value
            handler.headers = message
        return handler

    def test_reset_while_reading_post(self):
        for path in ("/api/builds", "/api/validate"):
            rfile = MagicMock()
            rfile.read.side_effect = ConnectionResetError
            handler = self.handler(path, rfile=rfile, send=MagicMock(),
                                   headers={"Content-Type": "application/json", "Content-Length": "2"})
            with self.subTest(path):
                handler.do_POST()
                handler.send.assert_not_called()
                handler.log_error.assert_not_called()
                self.assertTrue(handler.close_connection)

    def test_broken_pipe_while_sending_json(self):
        wfile = MagicMock()
        wfile.write.side_effect = BrokenPipeError
        handler = self.handler("/x", wfile=wfile)
        handler.send(200, {})
        self.assertTrue(handler.close_connection)

    def test_broken_pipe_while_downloading(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, job.dir, ignore_errors=True)
        (job.dir / "a.apk").write_bytes(b"apk")
        job.set(status="done", apk=job.dir / "a.apk", finished=time.time())
        for error in (BrokenPipeError, ConnectionResetError):
            def fail(source, target, error=error):
                self.assertEqual(job.active_downloads, 1)
                raise error

            handler = self.handler(f"/api/builds/{job.id}/download")
            with self.subTest(error), patch.object(main, "JOBS", {job.id: job}), \
                    patch.object(main.shutil, "copyfileobj", fail):
                handler.do_GET()
                self.assertTrue(handler.close_connection)
                self.assertEqual(job.active_downloads, 0)


class LimitTests(unittest.TestCase):
    setUp = ApiTests.setUp

    def raw(self, length, body=b""):
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5) as sock:
            sock.sendall(b"POST /api/validate HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: " + length.encode() + b"\r\n\r\n" + body)
            reply = b"".join(iter(lambda: sock.recv(65536), b""))
        head = reply.split(b"\r\n\r\n")[0].decode("latin-1").lower()
        return int(head.split()[1]), head

    def test_huge_content_length(self):
        self.assertEqual(self.raw("9" * 5000)[0], 413)

    def test_leading_zeros_are_valid(self):
        body = json.dumps({"kind": "html", "code": "<p>", "package_name": "com.a.b"}).encode()
        self.assertEqual(self.raw("0" * 12 + str(len(body)), body)[0], 200)

    def test_oversized_body_is_not_read_and_closes(self):
        # No se envía el cuerpo: la respuesta debe llegar sin esperarlo.
        status, head = self.raw(str(main.MAX_UPLOAD * 2 + 2_000_001))
        self.assertEqual(status, 413)
        self.assertIn("connection: close", head)

    def pending_jobs(self):
        jobs = {}
        for index in range(main.MAX_PENDING_BUILDS):
            job = main.Job("html")
            job.status = "running" if index % 2 else "queued"
            jobs[job.id] = job
        return jobs

    def test_queue_limit(self):
        main.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        body = {"kind": "html", "code": "<p>", "package_name": "com.a.b"}
        with patch.object(main, "JOBS", self.pending_jobs()):
            before = set(main.JOBS_DIR.iterdir())
            with patch.object(main.threading, "Thread") as thread:
                with self.assertRaises(main.HTTPError) as caught:
                    main.create_build(body)
                thread.assert_not_called()
            self.assertEqual(caught.exception.status, 429)
            status = ApiTests.call(self, "builds", body)[0]
            self.assertEqual(status, 429)
            self.assertEqual(len(main.JOBS), main.MAX_PENDING_BUILDS)
            self.assertEqual(set(main.JOBS_DIR.iterdir()), before)


class CleanupAndHealthTests(unittest.TestCase):
    setUp = ApiTests.setUp

    def test_active_download_blocks_cleanup(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        job.set(status="done", finished=time.time() - main.JOB_TTL - 5, active_downloads=1)
        with patch.object(main, "JOBS", {job.id: job}):
            main.cleanup_expired()
            self.assertIn(job.id, main.JOBS)
            self.assertTrue(job.dir.is_dir())
            job.active_downloads = 0
            main.cleanup_expired()
            self.assertNotIn(job.id, main.JOBS)
            self.assertFalse(job.dir.exists())

    def test_health_hides_tool_paths(self):
        with patch.object(main, "find_tool", lambda name: f"/opt/secreto/{name}"), \
                patch.object(main, "find_android_jar", return_value="/opt/secreto/android.jar"):
            tools = ApiTests.call(self, "health")[1]["tools"]
            self.assertTrue(tools)
            self.assertTrue(all(value is True for value in tools.values()))
            self.assertEqual(main.health_report()["tools"]["java"], "/opt/secreto/java")
        self.assertTrue(all(value is False for name, value in ApiTests.call(self, "health")[1]["tools"].items()
                            if name != "android.jar"))

    def test_gitignore_excludes_local_data(self):
        lines = (main.ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("data/debug.keystore", lines)
        self.assertIn("data/jobs/", lines)


class OutlineTests(unittest.TestCase):
    PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R/Outlines 4 0 R>>endobj\n"
           b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R>>endobj\n"
           b"4 0 obj<</First 5 0 R>>endobj\n5 0 obj<</Title(Uno \\(a\\))/Dest[3 0 R/Fit]/Next 5 0 R>>endobj\n")

    def test_outlines(self):
        self.assertEqual(main.extract_bookmarks(self.PDF), [{"title": "Uno (a)", "page": 1}])

    def test_unreadable_returns_empty(self):
        for data in (b"%PDF-1.4", self.PDF + b"/ObjStm", self.PDF + b"/Encrypt",
                     b"1 0 obj<</Type/Catalog/Pages " + b"[" * 5000):
            self.assertEqual(main.extract_bookmarks(data), [])


class HealthTests(unittest.TestCase):
    def test_engines_are_independent(self):
        with tempfile.TemporaryDirectory() as folder:
            web, pdf, missing = Path(folder, "w.apk"), Path(folder, "p.apk"), Path(folder, "no.apk")
            web.write_bytes(b"x")
            pdf.write_bytes(b"x")
            cases = ((web, pdf, (), (True, True, True)), (missing, pdf, (), (False, True, True)),
                     (web, missing, (), (True, False, True)), (web, pdf, ("apktool",), (False, False, True)),
                     (web, pdf, ("javac",), (True, True, False)))
            for web_apk, pdf_apk, absent, expected in cases:
                with self.subTest(expected=expected), patch.object(main, "TEMPLATE_APK", web_apk), \
                        patch.object(main, "PDF_TEMPLATE_APK", pdf_apk), \
                        patch.object(main, "find_android_jar", return_value="android.jar"), \
                        patch.object(main, "find_tool", lambda name: None if name in absent else name):
                    engines = main.health_report()["engines"]
                    self.assertEqual((engines["html"], engines["pdf"], engines["java"]), expected)
                    self.assertNotIn("py", engines)
                    self.assertNotIn("py", main.health_report()["missing_by_engine"])

    def test_android_jar_order(self):
        with tempfile.TemporaryDirectory() as sdk:
            for name in ("android-9", "android-33", "android-34", "android-36"):
                folder = Path(sdk, "platforms", name)
                folder.mkdir(parents=True)
                (folder / "android.jar").write_bytes(b"x")
            with patch.dict(os.environ, {"ANDROID_HOME": sdk}):
                self.assertEqual(Path(main.find_android_jar()).parent.name, "android-34")
        with tempfile.TemporaryDirectory() as sdk:
            folder = Path(sdk, "platforms", "android-32")
            folder.mkdir(parents=True)
            (folder / "android.jar").write_bytes(b"x")
            with patch.dict(os.environ, {"ANDROID_HOME": sdk}):
                self.assertIsNone(main.find_android_jar())


class IconTests(unittest.TestCase):
    def test_default_png(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "i.png")
            main.default_icon(path, 48)
            data = path.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        chunks, pos = {}, 8
        while pos < len(data):
            length, tag = struct.unpack(">I4s", data[pos:pos + 8])
            body = data[pos + 8:pos + 8 + length]
            self.assertEqual(struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0], zlib.crc32(tag + body))
            chunks[tag] = body
            pos += 12 + length
        self.assertEqual(list(chunks), [b"IHDR", b"IDAT", b"IEND"])
        self.assertEqual(struct.unpack(">IIBB", chunks[b"IHDR"][:10]), (48, 48, 8, 6))
        self.assertEqual(len(zlib.decompress(chunks[b"IDAT"])), 48 * (1 + 48 * 4))


class LanTests(unittest.TestCase):
    def test_lan_download_url(self):
        server = main.create_server("0.0.0.0", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        job.apk = job.dir / "a-debug.apk"
        job.apk.write_bytes(b"apk")
        job.status, job.finished = "done", time.time()
        main.JOBS[job.id] = job
        self.addCleanup(main.JOBS.pop, job.id, None)
        port = server.server_address[1]
        with patch.object(main, "lan_ip", return_value="192.168.1.50"):
            with urlopen(f"http://127.0.0.1:{port}/api/builds/{job.id}", timeout=5) as res:
                url = json.load(res)["download_url"]
        self.assertEqual(url, f"http://192.168.1.50:{port}/api/builds/{job.id}/download")


class NetworkUrlTests(unittest.TestCase):
    def lan(self, route, hosts=(), env=""):
        sock = MagicMock()
        sock.__enter__.return_value.getsockname.return_value = (route, 1)
        with patch.object(main.socket, "socket", return_value=sock), \
                patch.object(main.socket, "gethostbyname_ex", return_value=("h", [], list(hosts))), \
                patch.dict(os.environ, {"APKIT_LAN_IP": env}):
            return main.lan_ip()

    def test_lan_ip_filters_and_ranks(self):
        for bad in ("169.254.0.21", "127.0.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "192.168.56.1"):
            with self.subTest(bad):
                self.assertIsNone(self.lan(bad))
                self.assertEqual(self.lan(bad, ["192.168.1.7"]), "192.168.1.7")
        self.assertIsNone(self.lan("169.254.1.1", []))
        self.assertEqual(self.lan("172.16.0.2", ["192.168.1.7"]), "192.168.1.7")
        self.assertEqual(self.lan("172.20.0.1", ["10.0.0.5"]), "10.0.0.5")

    def test_lan_ip_override_is_validated(self):
        self.assertEqual(self.lan("192.168.1.7", env="10.1.2.3"), "10.1.2.3")
        self.assertEqual(self.lan("192.168.1.7", env="169.254.1.1"), "192.168.1.7")

    def test_virtualbox_override_and_blank_value(self):
        self.assertIsNone(self.lan("192.168.56.1", env="192.168.56.1"))
        self.assertEqual(self.lan("192.168.1.7", env="192.168.56.1"), "192.168.1.7")
        with patch.object(main, "lan_ip", return_value=None):
            for value, warned in (("", False), ("   ", False), ("192.168.56.1", True)):
                with self.subTest(value=value), patch.dict(os.environ, {"APKIT_LAN_IP": value}):
                    self.assertEqual("se ignora" in "".join(main.startup_urls("0.0.0.0", 8000)), warned)
                    self.assertIsNone(main.share_ip("0.0.0.0"))

    def test_share_ip_and_startup_lines(self):
        with patch.object(main, "lan_ip", return_value="192.168.1.50") as lan, \
                patch.dict(os.environ, {"APKIT_LAN_IP": ""}):
            lines = main.startup_urls("0.0.0.0", 8000)
            self.assertEqual(lan.call_count, 1)
            self.assertTrue(lines[0].endswith("http://127.0.0.1:8000"))
            self.assertIn("http://192.168.1.50:8000", lines[1])
            self.assertEqual(len(main.startup_urls("127.0.0.1", 8000)), 1)
            self.assertIsNone(main.share_ip("127.0.0.1"))
            self.assertEqual(main.share_ip("10.0.0.9"), "10.0.0.9")
        with patch.object(main, "lan_ip", return_value=None):
            self.assertIsNone(main.share_ip("0.0.0.0"))
            self.assertNotIn("http://0.0.0.0", "".join(main.startup_urls("0.0.0.0", 8000)))


class OriginAndHeaderTests(unittest.TestCase):
    setUp = ApiTests.setUp

    def request(self, method, path, headers, body=""):
        head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        with socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(f"{method} {path} HTTP/1.1\r\n{head}Connection: close\r\n\r\n{body}".encode())
            reply = b""
            while chunk := sock.recv(65536):
                reply += chunk
        return reply.decode("latin-1")

    def test_localhost_and_loopback_are_not_mixed(self):
        for origin, host, allowed in (("localhost", "localhost", True), ("127.0.0.1", "127.0.0.1", True),
                                      ("localhost", "127.0.0.1", False), ("127.0.0.1", "localhost", False)):
            reply = self.request("POST", "/api/validate", {"Host": host, "Origin": f"http://{origin}",
                                 "Content-Type": "application/json", "Content-Length": "2"}, "{}")
            with self.subTest(origin=origin, host=host):
                self.assertEqual(reply.split()[1] != "403", allowed)

    def test_security_headers(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        job.apk = job.dir / "a-debug.apk"
        job.apk.write_bytes(b"apk")
        job.status, job.finished = "done", time.time()
        main.JOBS[job.id] = job
        self.addCleanup(main.JOBS.pop, job.id, None)
        for path in ("/", "/api/health", f"/api/builds/{job.id}/download"):
            reply = self.request("GET", path, {"Host": "x"}).split("\r\n\r\n")[0]
            for header in ("X-Content-Type-Options: nosniff", "X-Frame-Options: DENY", "Referrer-Policy: no-referrer"):
                with self.subTest(path=path, header=header):
                    self.assertIn(header, reply)


class StatusBarJavaTests(unittest.TestCase):
    SOURCES = ("templates/webview-base/src/java/com/apkit/base/MainActivity.java",
               "templates/pdf-base/src/java/com/apkit/pdf/PdfActivity.java")

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "requiere un JDK")
    def test_contrast_choice_and_api21_darkening(self):
        # El java del mismo JDK que javac: en Windows el PATH puede traer uno más antiguo.
        javac = Path(shutil.which("javac")).resolve()
        java = javac.with_name("java" + javac.suffix)
        for relative in self.SOURCES:
            source = (Path(__file__).resolve().parents[2] / relative).read_text(encoding="utf-8")
            methods = "".join(re.search(rf"    private static \w+ {name}\(.*?\n    }}\n", source, re.S)[0]
                              for name in ("channel", "prefersDarkIcons", "darkenForLightIcons"))
            if "luminance(color)" in methods:
                methods += re.search(r"    private static double luminance\(.*?\n    }\n", source, re.S)[0]
            program = ('public class T {\n' + methods + 'public static void main(String[] a) {\n'
                       'for (int c : new int[]{0x000000,0x4D4D8F,0x7D7DFF,0x808080,0xA0A0A0,0xFFFFFF,0xFFFF00})\n'
                       'System.out.print((prefersDarkIcons(c) ? 1 : 0) + "" + '
                       '(prefersDarkIcons(darkenForLightIcons(0xFF000000 | c)) ? 1 : 0) + " ");\n}}\n')
            with self.subTest(relative), tempfile.TemporaryDirectory() as folder:
                Path(folder, "T.java").write_text(program, encoding="utf-8")
                subprocess.run([str(javac), "T.java"], cwd=folder, check=True, capture_output=True, timeout=60)
                out = subprocess.run([str(java), "-cp", folder, "T"], capture_output=True, text=True, timeout=60)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(out.stdout.split(), ["00", "00", "10", "10", "10", "10", "10"])


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import release  # noqa: E402
TOKEN = "t0ken-de-prueba-1234"


def run_py(code, **env):
    return subprocess.run([sys.executable, "-c", "import main\n" + code], cwd=ROOT / "backend",
                          env={**os.environ, **env}, capture_output=True, text=True, timeout=30)


class Batch1Tests(unittest.TestCase):
    def test_env_int(self):
        for raw in ("0", "-1", "abc", "11"):
            with self.subTest(raw), patch.dict(os.environ, {"X": raw}), self.assertRaises(SystemExit):
                main._env_int("X", 5, 1, 10)

    def test_empty_data_dir(self):
        out = run_py("print(main.DATA)", APKIT_DATA="").stdout.strip()
        self.assertEqual(Path(out), ROOT / "data")

    def test_instance_lock_across_processes(self):
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        job = Path(data, "jobs", "a" * 32)
        with patch.object(main, "DATA", Path(data)):
            handle = main.lock_instance()
        job.mkdir(parents=True)
        start = "main.create_server('127.0.0.1', 0).server_close()"
        self.assertIn("otra instancia", run_py(start, APKIT_DATA=data).stderr)
        self.assertTrue(job.exists())
        handle.close()
        self.assertEqual(run_py(start, APKIT_DATA=data).returncode, 0)

    def test_zip_header_mismatch(self):
        data = make_zip("a/b.txt")
        release.check_zip(data)
        with self.assertRaises(ValueError):
            release.check_zip(data.replace(b"a/b.txt", b"a\\b.txt", 1))


class Batch2Tests(unittest.TestCase):
    def setUp(self):
        ApiTests.setUp(self)
        for item in (patch.object(main, "ACCESS_TOKEN", TOKEN), patch.dict(main.AUTH_FAILURES, clear=True)):
            item.start()
            self.addCleanup(item.stop)

    def req(self, path, body=None, method=None, **headers):
        headers = {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}
        data = None if body is None else json.dumps(body).encode()
        try:
            with urlopen(Request(self.url + path, data, headers, method=method), timeout=5) as res:
                return res.status, res.headers, res.read()
        except HTTPError as err:
            with err:
                return err.code, err.headers, err.read()

    def test_auth_cookie_and_logout(self):
        body = {"kind": "html", "code": "<p>", "package_name": "com.a.b"}
        self.assertEqual(self.req("validate", body)[0], 401)
        for headers in ({"X_APKit_Token": TOKEN}, {"Authorization": "Bearer " + TOKEN},
                        {"Cookie": 'mal="; apkit_token=' + TOKEN}):
            self.assertEqual(self.req("validate", body, **headers)[0], 200)
        status, head, _ = self.req("auth", {"token": TOKEN})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly; SameSite=Strict; Path=/", head["Set-Cookie"])
        self.assertIn("Max-Age=0", self.req("logout", {})[1]["Set-Cookie"])
        _, head, raw = self.req("health")
        self.assertTrue(json.loads(raw)["auth_required"])
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertEqual(head["Server"], f"apkit/{main.VERSION}")

    def test_rate_limit(self):
        codes = [self.req("auth", {"token": "no"})[0] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])

    def test_origin(self):
        own = self.url[:-len("/api/")]
        for origin, status in ((own, 200), ("null", 403), ("https" + own[4:], 403), ("http://evil.test", 403),
                               ("http://127.0.0.1:1", 403), ("http://u@" + own[7:], 403), ("http://[", 403)):
            with self.subTest(origin):
                self.assertEqual(self.req("auth", {"token": TOKEN}, Origin=origin)[0], status)

    def test_bad_json_and_types(self):
        auth = {"X_APKit_Token": TOKEN}
        for body in ([], "texto", 123, {"kind": []}, {"kind": "html", "code": 5},
                     {"kind": "html", "code": "x", "package_name": "com.a.b", "orientation": []},
                     {"kind": "html", "code": "x", "package_name": "com.a.b", "permissions": ["NOPE"]},
                     {"kind": "html", "file_b64": "@@@="}):
            with self.subTest(body=body):
                self.assertEqual(self.req("builds", body, **auth)[0], 400)

    def test_content_length(self):
        base = f"POST /api/validate HTTP/1.1\r\nHost: x\r\nX-APKit-Token: {TOKEN}\r\nContent-Type: application/json\r\n"
        for extra, code in (("", 411), ("Content-Length: -1\r\n", 400), ("Content-Length: 2\r\n" * 2, 400),
                            ("Content-Length: 99999999999\r\n", 413), ("Transfer-Encoding: chunked\r\n", 400)):
            with self.subTest(extra), socket.create_connection(self.server.server_address, timeout=5) as sock:
                sock.sendall((base + extra + "\r\n").encode())
                reply = sock.makefile("rb").read()
                self.assertIn(f" {code} ".encode(), reply)
                self.assertIn(b"Connection: close", reply)

    def test_head_download(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        job.apk = job.dir / "a.apk"
        job.apk.write_bytes(b"apk")
        job.status, job.finished = "done", time.time()
        with patch.dict(main.JOBS, {job.id: job}):
            path = f"builds/{job.id}/download"
            status, head, raw = self.req(path, method="HEAD", Cookie="apkit_token=" + TOKEN)
            self.assertEqual((status, head["Content-Length"], raw), (200, "3", b""))
            for headers in ({}, {"X_APKit_Token": "mal"}):
                self.assertEqual(self.req(path, method="HEAD", **headers)[::2], (401, b""))
            job.apk.unlink()
            self.assertEqual(self.req(path, method="HEAD", X_APKit_Token=TOKEN)[0], 410)
        self.assertEqual(self.req(path, method="HEAD", X_APKit_Token=TOKEN)[0], 404)
        self.assertEqual(job.active_downloads, 0)

    def test_png(self):
        path = Path(os.environ["APKIT_DATA"], "i.png")
        main.default_icon(path, 16)
        png = path.read_bytes()
        self.assertTrue(main.valid_png(png))
        for bad in (png[:-1], png + b"x", png[:29] + b"\0\0\0\0" + png[33:]):
            self.assertFalse(main.valid_png(bad))
        main.write_png(path, 1, lambda x, y: (0, 0, 0))
        huge = bytearray(path.read_bytes())
        huge[16:20] = struct.pack(">I", 2049)
        huge[29:33] = struct.pack(">I", zlib.crc32(huge[12:29]))
        self.assertFalse(main.valid_png(bytes(huge)))

    def test_slots(self):
        with patch.object(main, "UPLOAD_SLOTS", threading.Semaphore(0)):
            body = {"kind": "html", "code": "<p>", "package_name": "com.a.b"}
            self.assertEqual(self.req("validate", body, X_APKit_Token=TOKEN)[0], 429)
            self.assertEqual(self.req("auth", {"token": TOKEN})[0], 200)
        server = self.server
        # Los hilos de las peticiones anteriores deben liberar su cupo antes de cambiar el semáforo.
        for _ in range(main.MAX_HTTP_CONNECTIONS):
            self.assertTrue(server.slots.acquire(timeout=5))
        with patch.object(server, "slots", threading.BoundedSemaphore(1)):
            server.slots.acquire()
            with socket.create_connection(server.server_address, timeout=5) as sock:
                self.assertIn(b" 503 ", sock.recv(1024))
            server.slots.release()
            with patch.object(threading.Thread, "start", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                server.process_request(MagicMock(), ("127.0.0.1", 1))
            self.assertTrue(server.slots.acquire(blocking=False))
            server.slots.release()

def clean_budget(test):
    """Las pruebas con run_job/Thread simulados dejan reservas: cada prueba de presupuesto parte de cero."""
    ApiTests.setUp(test)
    budget = patch.object(main, "PENDING_BYTES", 0)
    budget.start()
    test.addCleanup(budget.stop)


def zip_of(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def finished_apk_job(test, **state):
    job = main.Job("html")
    job.dir.mkdir(parents=True)
    test.addCleanup(shutil.rmtree, job.dir, True)
    job.apk = job.dir / "a.apk"
    job.apk.write_bytes(b"apk")
    job.status, job.finished = "done", time.time()
    job.__dict__.update(state)
    return job


BODY = {"kind": "html", "code": "<p>", "package_name": "com.a.b"}


class Batch2PendingTests(unittest.TestCase):
    setUp = Batch2Tests.setUp
    req = Batch2Tests.req

    def test_check_token(self):
        for bad in ("a\x01b", "a\x7fb", "a b", "a\tb", "a;b", "a,b", 'a"b', "a\\b", "señal"):
            with self.subTest(repr(bad)), patch.object(main, "ACCESS_TOKEN", bad), self.assertRaises(SystemExit):
                main.check_token()
        with patch.object(main, "ACCESS_TOKEN", "corto"), patch.object(main.sys, "stderr", io.StringIO()) as err:
            main.check_token()
            self.assertIn("16", err.getvalue())

    def test_busy_response_headers(self):
        with patch.object(self.server, "slots", threading.Semaphore(0)):
            with socket.create_connection(self.server.server_address, timeout=5) as sock:
                head, body = sock.makefile("rb").read().split(b"\r\n\r\n", 1)
        self.assertIn(b" 503 ", head)
        self.assertIn(b"Connection: close", head)
        self.assertIn(b"Content-Length: %d\r\n" % len(body), head + b"\r\n")

    def test_thread_failure_closes_request(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError), \
                patch.object(self.server, "shutdown_request") as close, self.assertRaises(RuntimeError):
            self.server.process_request("conexion", ("127.0.0.1", 1))
        close.assert_called_once_with("conexion")

    def test_cookie_attributes(self):
        cookie = self.req("auth", {"token": TOKEN})[1]["Set-Cookie"]
        self.assertNotIn("Secure", cookie)
        self.assertNotIn("Domain=", cookie)

    def test_origin_on_logout(self):
        own = self.url[:-len("/api/")]
        for origin in ("null", "http://evil.test", own + "/", own + "/x", own + "?a=1", own + "?",
                       own + "#f", own + "#"):
            with self.subTest(origin):
                self.assertEqual(self.req("logout", {}, Origin=origin)[0], 403)
        self.assertEqual(self.req("logout", {}, Origin=own)[0], 200)

    def test_head_not_ready(self):
        for status in ("queued", "running", "error"):
            job = finished_apk_job(self, status=status)
            with self.subTest(status), patch.dict(main.JOBS, {job.id: job}):
                result = self.req(f"builds/{job.id}/download", method="HEAD", X_APKit_Token=TOKEN)
                self.assertEqual(result[::2], (409, b""))

    def test_auth_failures_are_purged(self):
        main.AUTH_FAILURES["127.0.0.1"] = [time.monotonic() - main.AUTH_WINDOW - 1]
        self.assertEqual(self.req("auth", {"token": TOKEN})[0], 200)
        self.assertNotIn("127.0.0.1", main.AUTH_FAILURES)
        main.AUTH_FAILURES.update({str(n): [-1e9] for n in range(main.AUTH_MAX_TRACKED + 1)})
        self.req("auth", {"token": "no"})
        self.assertEqual(list(main.AUTH_FAILURES), ["127.0.0.1"])

    def test_status(self):
        self.assertEqual(self.req("status")[0], 401)
        job = finished_apk_job(self)
        with patch.object(main, "JOBS", {job.id: job}):
            status, _, raw = self.req("status", X_APKit_Token=TOKEN)
        info = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(info["counts"], {"queued": 0, "running": 0, "done": 1, "error": 0})
        self.assertEqual(set(info), {"counts", "pending_limit", "pending_bytes", "pending_bytes_limit",
                                     "disk_bytes", "disk_limit"})
        self.assertGreaterEqual(info["disk_bytes"], 3)
        self.assertNotIn(os.environ["APKIT_DATA"].encode(), raw)


class LogTests(unittest.TestCase):
    def check(self, job):
        lines = job.public()["logs"]
        self.assertLessEqual(len(lines), main.MAX_LOG_LINES)
        self.assertLessEqual(sum(len(x.encode()) for x in lines), main.MAX_LOG_BYTES)
        self.assertLessEqual(max(map(len, lines)), main.MAX_LOG_LINE_CHARS)
        return lines

    def test_line_count_and_single_marker(self):
        job = main.Job("html")
        for n in range(3500):
            job.log(f"linea {n}\x00\x1b[0m\r\nfin")
        lines = self.check(job)
        self.assertEqual((lines.count(main.LOG_MARKER), lines[0]), (1, main.LOG_MARKER))
        self.assertIn("linea 3499", lines[-1])
        self.assertFalse(any(main.CONTROL_RE.search(x) for x in lines))

    def test_byte_budget_with_multibyte(self):
        job = main.Job("html")
        for _ in range(400):
            job.log("€" * 5000)
        self.assertEqual(self.check(job)[0], main.LOG_MARKER)
        self.assertEqual(job.log_bytes, sum(len(x.encode()) for x in job.logs))

    def test_huge_subprocess_line(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, job.dir, True)
        sizes, original = [], job.log
        job.log = lambda text: (sizes.append(len(text)), original(text))
        main.run_command([sys.executable, "-c", "print('x' * 100_000); print('despues')"], job)
        self.assertLessEqual(max(sizes), main.MAX_LOG_LINE_CHARS)
        lines = self.check(job)
        self.assertEqual(len(lines), 3)  # orden, línea truncada y la siguiente
        self.assertTrue(lines[-1].endswith("despues"))


class SdkSelectionTests(unittest.TestCase):
    def make(self, sdk, *paths):
        for path in paths:
            target = Path(sdk, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x")

    def test_only_api_36(self):
        with tempfile.TemporaryDirectory() as sdk, patch.dict(os.environ, {"ANDROID_HOME": sdk}):
            self.make(sdk, "platforms/android-36/android.jar")
            self.assertIsNone(main.find_android_jar())
            server = main.create_server("127.0.0.1", 0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/api/health"
                with urlopen(url, timeout=5) as res:
                    report = json.load(res)
            finally:
                server.shutdown()
                server.server_close()
            message = " ".join(report["missing_by_engine"]["java"])
            self.assertIn("API 33–34", message)
            self.assertIn("android-36", message)

    def test_single_folder_beats_path(self):
        with tempfile.TemporaryDirectory() as sdk, tempfile.TemporaryDirectory() as other, \
                patch.dict(os.environ, {"ANDROID_HOME": sdk}):
            self.make(sdk, *(f"build-tools/{v}/{t}.exe" for v in ("33.0.0", "34.0.0", "36.0.0")
                             for t in main.SDK_TOOLS), "build-tools/34.0.1/zipalign.exe")
            self.make(other, "aapt2")
            with patch.object(main.shutil, "which", lambda name: str(Path(other, name))):
                folders = {Path(main.find_tool(t)).parent.name for t in main.SDK_TOOLS}
                self.assertEqual(folders, {"34.0.0"})
                self.assertIn("AVISO", " ".join(main.sdk_report()))
                self.assertEqual(Path(main.find_tool("apktool")).parent, Path(other))


class DiskTests(unittest.TestCase):
    setUp = clean_budget
    call = ApiTests.call

    def test_failed_rmtree_keeps_job(self):
        job = finished_apk_job(self, finished=1)
        with patch.object(main, "JOBS", {job.id: job}), patch.object(main.shutil, "rmtree"), \
                patch("builtins.print") as printed:
            main.cleanup_expired()
            self.assertIn(job.id, main.JOBS)
            self.assertFalse(job.deleting)
            printed.assert_not_called()

    def test_reports_only_freed_bytes(self):
        job = finished_apk_job(self, finished=1)
        (job.dir / "otro").write_bytes(b"12345")
        with patch.object(main, "JOBS", {job.id: job}), \
                patch.object(main.shutil, "rmtree", lambda *a, **k: (job.dir / "otro").unlink()), \
                patch("builtins.print") as printed:
            main.cleanup_expired()
        self.assertIn(" 5 bytes", printed.call_args[0][0])

    def test_dir_size_ignores_symlinks(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as outside:
            Path(outside, "grande").write_bytes(b"x" * 100)
            Path(folder, "a").write_bytes(b"xy")
            try:
                os.symlink(outside, Path(folder, "enlace"), target_is_directory=True)
            except OSError:
                self.skipTest("sin permiso para crear symlinks")
            self.assertEqual(main.dir_size(folder), 2)

    def test_disk_full_is_507(self):
        with patch.object(main, "MAX_JOBS_DISK_BYTES", 1), patch.dict(main.JOBS, clear=True):
            self.assertEqual(self.call("builds", BODY)[0], 507)
            self.assertEqual(main.JOBS, {})
            self.assertEqual(main.PENDING_BYTES, 0)

    def test_running_command_is_stopped(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, job.dir, True)
        code = "import time; open('grande','wb').write(b'x'*4096); time.sleep(10)"
        with patch.object(main, "JOBS", {job.id: job}), patch.object(main, "DISK_CHECK_SECONDS", 0.1), \
                patch.object(main, "MAX_JOBS_DISK_BYTES", main.dir_size(main.JOBS_DIR) + 1000):
            start = time.monotonic()
            with self.assertRaisesRegex(main.JobError, "disco"):
                main.run_command([sys.executable, "-c", code], job)
        self.assertLess(time.monotonic() - start, 15)

    def test_only_largest_job_is_stopped(self):
        small, large = (finished_apk_job(self, status="running") for _ in range(2))
        (large.dir / "grande").write_bytes(b"x" * 4096)
        with patch.object(main, "JOBS", {j.id: j for j in (small, large)}), \
                patch.object(main, "MAX_JOBS_DISK_BYTES", 1):
            self.assertFalse(main.check_disk(small))
            self.assertTrue(main.check_disk(large))
            self.assertFalse(main.check_disk(small))

    def test_run_job_keeps_only_apk(self):
        job = main.Job("html")
        job.dir.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, job.dir, True)
        source = job.dir / "source.bin"
        source.write_bytes(b"<p>x</p>")

        def builder(job, *_):
            (job.dir / "src").mkdir()
            for name in ("src/a", "unsigned.apk", "app.apk.idsig", "app.apk"):
                (job.dir / name).write_bytes(b"x")
            job.apk = job.dir / "app.apk"

        report = {"missing_by_engine": {"html": []}}
        with patch.object(main, "build_webview", builder), patch.object(main, "health_report", return_value=report):
            main.run_job(job, "index.html", source, {"package_name": "com.a.b"})
        self.assertEqual(job.status, "done")
        self.assertEqual([p.name for p in job.dir.iterdir()], ["app.apk"])

    def test_active_download_blocks_delete(self):
        job = finished_apk_job(self, finished=1, active_downloads=1)
        with patch.object(main, "JOBS", {job.id: job}), patch.object(main.shutil, "rmtree") as rmtree:
            main.cleanup_expired()
        rmtree.assert_not_called()


class BudgetTests(unittest.TestCase):
    setUp = clean_budget
    call = ApiTests.call

    def post(self, path, length, sent=b""):
        with socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(f"POST /api/{path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {length}\r\n\r\n".encode() + sent)
            return sock.makefile("rb").read()

    def settled(self):
        for _ in range(200):
            if main.PENDING_BYTES == 0:
                return True
            time.sleep(0.02)

    def test_limits_are_consistent(self):
        main.check_limits()
        with patch.object(main, "MAX_PENDING_SOURCE_BYTES", 1), self.assertRaises(SystemExit):
            main.check_limits()

    def test_reservation_rejects_before_reading(self):
        with patch.object(main, "MAX_PENDING_SOURCE_BYTES", 100), \
                patch.object(main.Handler, "read_exact") as read:
            for path in ("builds", "validate"):
                self.assertIn(b" 429 ", self.post(path, 101))
            read.assert_not_called()
        self.assertTrue(self.settled())

    def test_reservation_released_after_errors(self):
        for body in ({**BODY, "file_b64": "@@@="}, {**BODY, "package_name": "mal"}, {"kind": "no"}):
            for path in ("builds", "validate"):
                with self.subTest(path=path, body=body):
                    self.call(path, body)
                    self.assertTrue(self.settled())

    def test_concurrent_reservations(self):
        leases = [main.Lease(), main.Lease()]
        with patch.object(main, "MAX_PENDING_SOURCE_BYTES", 10):
            leases[0].resize(8)
            with self.assertRaises(main.HTTPError):
                leases[1].resize(3)
        for lease in leases:
            lease.close()
            lease.close()
        self.assertEqual(main.PENDING_BYTES, 0)

    def test_padding_is_discounted(self):
        self.assertEqual(main.decode_b64(base64.b64encode(b"abcd").decode(), 4, "x"), b"abcd")
        with self.assertRaises(main.HTTPError):
            main.decode_b64(base64.b64encode(b"abcde").decode(), 4, "x")

    def test_slot_held_during_read_input_only(self):
        slots, seen = threading.Semaphore(1), {}
        original, finished = main.read_input, threading.Event()

        def free():
            ok = slots.acquire(blocking=False)
            if ok:
                slots.release()
            return ok

        def spy(*args):
            seen["reading"] = free()
            return original(*args)

        def fake_run_job(job, name, data, cfg):
            seen.update(building=free(), source=data.read_bytes(), reserved=job.reserved_bytes)
            main.release_bytes(job.reserved_bytes)
            finished.set()

        with patch.object(main, "UPLOAD_SLOTS", slots), patch.object(main, "read_input", spy), \
                patch.object(main, "run_job", fake_run_job), patch.dict(main.JOBS, clear=True):
            self.assertEqual(self.call("builds", BODY)[0], 202)
            self.assertTrue(finished.wait(5))
        self.assertEqual(seen, {"reading": False, "building": True, "source": b"<p>", "reserved": 3})
        self.assertTrue(self.settled())

    def test_thread_failure_releases_everything(self):
        with patch.dict(main.JOBS, clear=True), \
                patch.object(main.threading, "Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                main.create_build(dict(BODY))
            self.assertEqual((main.JOBS, main.PENDING_BYTES), ({}, 0))

    def test_slow_upload_is_408(self):
        import select
        with patch.object(main, "UPLOAD_READ_TIMEOUT", 0.5), \
                socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(b"POST /api/validate HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: 1000\r\n\r\n")
            start = time.monotonic()
            reply = b""
            for _ in range(8):  # goteo: deja de enviar apenas responde el servidor
                if select.select([sock], [], [], 0)[0]:
                    reply = sock.recv(4096)
                    break
                try:
                    sock.sendall(b" ")
                except OSError:
                    break
                if select.select([sock], [], [], 0.1)[0]:
                    reply = sock.recv(4096)
                    break
            if not reply:
                reply = sock.recv(4096)
        self.assertIn(b" 408 ", reply)
        self.assertLess(time.monotonic() - start, 4)
        self.assertTrue(self.settled())


class NoDecode(bytes):
    def decode(self, *args, **kwargs):
        raise AssertionError("no debe decodificarse")


class HtmlDiagnosisTests(unittest.TestCase):
    def warnings(self, files):
        report = main.validate_source("html", "x.zip", zip_of(files), "com.a.b")
        self.assertTrue(report["ok"], report)
        return " | ".join(report["warnings"])

    def test_mixed_content(self):
        for snippet in ('<img src="http://a.test/1">', '<link href="http://a.test/2">',
                        '<video poster="HTTP://a.test/3"></video>', '<object data="http://a.test/4"></object>',
                        '<img srcset="data:image/png;base64,AA 1x, http://a.test/5 2x">',
                        "<style>@import 'http://a.test/6';</style>", '<p style="background:url(http://a.test/7)">',
                        '<script src="//servidor/8.js"></script>'):
            with self.subTest(snippet):
                self.assertIn("Contenido mixto", self.warnings({"index.html": snippet}))
        self.assertIn("Contenido mixto", self.warnings(
            {"index.html": "<p>", "a.css": "b{x:url('http://a.test/9')}"}))

    def test_links_and_comments_are_ignored(self):
        files = {"index.html": '<a href="http://a.test">x</a><!-- <img src="http://a.test/1"> -->'
                               '<style>/* url(http://a.test/2) */</style><script>"<img src=no.png>"</script>',
                 "a.css": "/* @import 'http://a.test/3'; url(no.png) */"}
        self.assertEqual(self.warnings(files), "")

    def test_local_references(self):
        files = {"index.html": '<link href="css/style.css"><img src="a%20b.png?v=1#sec"><img src="data:x,y">'
                               '<a href="no.html">x</a><img src="${x}.png"><img src="{{y}}"><iframe src="sub">',
                 "css/style.css": "b{x:url(../img/x.png)} c{x:url(#sec)}",
                 "img/x.png": "x", "a b.png": "x", "sub/index.html": "<p>"}
        self.assertNotIn("Falta", self.warnings(files))
        del files["img/x.png"]
        out = self.warnings(files)
        self.assertEqual(out.count("Falta un archivo local"), 1)
        self.assertIn("../img/x.png (usado en css/style.css)", out)

    def test_reference_warnings_are_capped(self):
        out = self.warnings({"index.html": "".join(f'<img src="{n}.png">' for n in range(30))})
        self.assertEqual(out.count("Falta un archivo local"), 10)

    def test_base_nested_multiple_and_large(self):
        self.assertIn("<base href", self.warnings({"index.html": '<base href="/x/"><img src="y.png">'}))
        out = self.warnings({"sitio/index.html": "<p>", "sitio/b/index.html": "<p>",
                             "sitio/v.bin": b"0" * (5 * 1024 * 1024 + 1)})
        for text in ("anidado; se usa sitio/index.html", "varios index.html", "más de 5 MB"):
            self.assertIn(text, out)

    def test_single_html(self):
        report = main.validate_source("html", "a.html", b'<p><img src="x.png"><a href="y.html">y</a>', "com.a.b")
        self.assertIn("sube un .zip", " ".join(report["warnings"]))
        self.assertNotIn("y.html", " ".join(report["warnings"]))

    def test_binary_sources_are_not_decoded(self):
        for kind, name, data in (("pdf", "a.pdf", b"%PDF-1.4"), ("html", "a.zip", make_zip("index.html"))):
            with self.subTest(kind):
                self.assertTrue(main.validate_source(kind, name, NoDecode(data), "com.a.b")["ok"])

    def test_sha256_in_blocks(self):
        data = os.urandom(2 * 1_048_576 + 7)
        sizes, real = [], main.hashlib.sha256

        class Spy:
            def __init__(self):
                self.inner = real()

            def update(self, chunk):
                sizes.append(len(chunk))
                self.inner.update(chunk)

            def hexdigest(self):
                return self.inner.hexdigest()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "a")
            path.write_bytes(data)
            with patch.object(main.hashlib, "sha256", Spy):
                self.assertEqual(main.sha256_file(path), real(data).hexdigest())
        self.assertEqual(sizes, [1_048_576, 1_048_576, 7])


class ReleaseCheckTests(unittest.TestCase):
    def test_utf8_flag_mismatch(self):
        data = bytearray(zip_of({"a.txt": "x"}))
        data[7] |= 0x08  # bit 0x800 solo en la cabecera local
        with self.assertRaises(ValueError):
            release.check_zip(bytes(data))

    def test_duplicates_and_case_collision(self):
        for names in (("a.txt", "b.txt"), ("a.txt", "A.txt")):
            data = zip_of({names[0]: "1", names[1]: "2"})
            if names[1] == "b.txt":
                data = data.replace(b"b.txt", b"a.txt")
            with self.subTest(names), self.assertRaisesRegex(ValueError, "duplicada"):
                release.check_zip(data)

    def test_cp437_name_is_valid(self):
        data = zip_of({"a_b.txt": "x"}).replace(b"a_b.txt", b"a\x82b.txt")
        release.check_zip(data)
        self.assertEqual(zipfile.ZipFile(io.BytesIO(data)).namelist(), ["aéb.txt"])

    def test_metadata_folder_is_allowed(self):
        self.assertFalse(release.banned("templates/pdf-base/src/metadata/a.xml"))
        self.assertTrue(release.banned("templates/pdf-base/src/data/a.xml"))


def load_build_template():
    spec = importlib.util.spec_from_file_location(
        "apkit_bt", Path(release.ROOT, "templates", "webview-base", "build_template.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Lote4BackendTests(unittest.TestCase):
    setUp = clean_budget
    call = ApiTests.call

    def test_restoring_timeout_on_closed_socket(self):
        handler = main.Handler.__new__(main.Handler)
        handler.rfile = io.BytesIO(b"{}")

        class Closed:
            def gettimeout(self):
                return 60

            def settimeout(self, value):
                if value == 60:
                    raise OSError(10038, "no es un socket")

        handler.connection = Closed()
        with patch.object(main, "UPLOAD_READ_TIMEOUT", 5):
            self.assertEqual(handler.read_exact(2), b"{}")
            handler.rfile = io.BytesIO(b"")
            with patch.object(main.time, "monotonic", side_effect=[0, 99]), \
                    self.assertRaises(main.HTTPError) as caught:
                handler.read_exact(2)
        self.assertEqual(caught.exception.status, 408)

    def test_zero_padded_content_length(self):
        with socket.create_connection(self.server.server_address, timeout=5) as sock:
            sock.sendall(b"POST /api/auth HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: " + b"0" * 5000 + b"\r\n\r\n")
            self.assertIn(b" 400 ", sock.makefile("rb").readline())

    def test_zip_external_resources(self):
        def warnings(page):
            report = main.validate_source("html", "a.zip", zip_of({"index.html": page}), "com.a.b")
            return report["warnings"]
        self.assertIn(main.EXTERNAL_WARNING, warnings('<img src="https://cdn.example/a.png">'))
        for page in ('<a href="https://cdn.example">x</a>', '<link rel="canonical" href="https://cdn.example/">',
                     '<link href="https://cdn.example/" rel="dns-prefetch">'):
            with self.subTest(page):
                self.assertEqual(warnings(page), [])
        self.assertIn(main.EXTERNAL_WARNING, warnings('<link rel="stylesheet" href="https://cdn.example/a.css">'))

    def test_first_base_and_url_boundary(self):
        self.assertEqual(main.html_refs('<base href="a/"><base href="b/">')[1], "a/")
        self.assertEqual(list(main.css_refs("x{a:myurl(no.png);b:url(si.png)}")), ["si.png"])

    def test_partial_single_html_diagnosis(self):
        self.assertIn(main.DIAG_PARTIAL, main.diagnose_html("<p>" + "x" * main.DIAG_FILE_CHARS))
        self.assertNotIn(main.DIAG_PARTIAL, main.diagnose_html("<p>x</p>"))

    def test_only_ipv4(self):
        for host in ("::1", "::"):
            with self.subTest(host), self.assertRaisesRegex(SystemExit, "IPv4"):
                main.create_server(host, 0)


class Lote4BuildToolsTests(unittest.TestCase):
    def test_partial_build_tools_are_not_completed_from_path(self):
        with tempfile.TemporaryDirectory() as sdk, tempfile.TemporaryDirectory() as other, \
                patch.dict(os.environ, {"ANDROID_HOME": sdk}):
            folder = Path(sdk, "build-tools", "34.0.0")
            folder.mkdir(parents=True)
            for tool in main.SDK_TOOLS[:3]:
                Path(folder, tool + ".exe").write_bytes(b"x")
            Path(sdk, "build-tools", "99.0.0").write_bytes(b"archivo suelto")
            fourth = str(Path(other, main.SDK_TOOLS[3]))
            with patch.object(main.shutil, "which", lambda n: fourth if n == main.SDK_TOOLS[3] else None):
                self.assertEqual(main.build_tools_dir(), folder)
                self.assertIsNone(main.find_tool(main.SDK_TOOLS[3]))
                report = " ".join(main.sdk_report())
            self.assertIn("faltan apksigner", report)
            self.assertIn("pero no se usa", report)

    def test_complete_path_beats_partial_folder(self):
        with tempfile.TemporaryDirectory() as sdk, patch.dict(os.environ, {"ANDROID_HOME": sdk}):
            folder = Path(sdk, "build-tools", "34.0.0")
            folder.mkdir(parents=True)
            Path(folder, "aapt2.exe").write_bytes(b"x")
            with patch.object(main.shutil, "which", lambda n: "/otra/" + n):
                self.assertEqual([main.find_tool(t) for t in main.SDK_TOOLS], ["/otra/" + t for t in main.SDK_TOOLS])
                self.assertIn("incompleta", " ".join(main.sdk_report()))


class ReleaseBuildTests(unittest.TestCase):
    def test_failed_build_keeps_previous_zip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in release.REQUIRED:
                Path(root, name).parent.mkdir(parents=True, exist_ok=True)
                Path(root, name).write_bytes(b"x")
            Path(root, "backend/main.py").write_text('VERSION = "9.9"\n', encoding="utf-8")
            apk = Path(root, "templates/webview-base/base.apk")
            apk.parent.mkdir(parents=True, exist_ok=True)
            apk.write_bytes(b"no es un zip")
            final = Path(root, "dist", "apkit_v9.9.zip")
            final.parent.mkdir()
            final.write_bytes(b"anterior")
            with patch.object(release, "ROOT", root), self.assertRaisesRegex(ValueError, "base.apk"):
                release.build()
            self.assertEqual(final.read_bytes(), b"anterior")
            self.assertEqual(list(final.parent.iterdir()), [final])


class TemplateRewriteTests(unittest.TestCase):
    NAME = "assets/www/index.html"
    DATE = (2024, 5, 6, 7, 8, 10)

    def setUp(self):
        self.bt = load_build_template()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.dest = Path(folder.name, "linked.apk"), Path(folder.name, "base.apk")

    def make(self, entries, backslash=True):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, method, payload in entries:
                info = zipfile.ZipInfo(name, self.DATE)
                info.compress_type, info.external_attr = method, 0o100644 << 16
                zf.writestr(info, payload)
        data = buf.getvalue()
        if backslash:  # solo la primera aparición: la cabecera local
            data = data.replace(b"assets/www/index.html", b"assets/www\\index.html", 1)
        self.source.write_bytes(data)
        return data

    def assert_rejected(self, pattern, **kwargs):
        self.dest.write_bytes(b"anterior")
        with self.assertRaisesRegex(ValueError, pattern):
            self.bt.rewrite_apk(self.source, self.dest, **kwargs)
        self.assertEqual(self.dest.read_bytes(), b"anterior")
        self.assertFalse(Path(str(self.dest) + ".tmp").exists())

    def test_repairs_backslash_in_local_header(self):
        self.make([(self.NAME, zipfile.ZIP_DEFLATED, b"<p>" * 100), ("resources.arsc", zipfile.ZIP_STORED, b"arsc")])
        with zipfile.ZipFile(self.source) as zf, self.assertRaises(zipfile.BadZipFile):
            zf.read(self.NAME)
        self.bt.rewrite_apk(self.source, self.dest, {"classes.dex": b"dex"})
        release.check_zip(self.dest.read_bytes())
        with zipfile.ZipFile(self.dest) as zf:
            self.assertEqual(zf.namelist(), [self.NAME, "resources.arsc", "classes.dex"])
            self.assertEqual(zf.read(self.NAME), b"<p>" * 100)
            for name, method in ((self.NAME, zipfile.ZIP_DEFLATED), ("resources.arsc", zipfile.ZIP_STORED)):
                info = zf.getinfo(name)
                self.assertEqual((info.compress_type, info.date_time, info.external_attr, info.flag_bits),
                                 (method, self.DATE, 0o100644 << 16, 0))

    def test_rejects_bad_crc_and_size(self):
        data = self.make([("a", zipfile.ZIP_STORED, b"contenido")], backslash=False)
        self.source.write_bytes(data.replace(b"contenido", b"Contenido"))
        self.assert_rejected("CRC")
        central = data.index(b"PK\x01\x02")
        broken = bytearray(data)
        broken[central + 24:central + 28] = (3).to_bytes(4, "little")  # file_size
        self.source.write_bytes(bytes(broken))
        self.assert_rejected("Tamaño")

    def test_rejects_collision_after_normalizing(self):
        self.make([("a/b", zipfile.ZIP_STORED, b"1"), ("a_b", zipfile.ZIP_STORED, b"2")], backslash=False)
        self.source.write_bytes(self.source.read_bytes().replace(b"a_b", b"a\\b"))
        self.assert_rejected("duplicada")

    def test_rejects_zip64(self):
        data = bytearray(self.make([("a", zipfile.ZIP_STORED, b"x")], backslash=False))
        data[18:26] = b"\xff" * 8  # tamaños de la cabecera local
        self.source.write_bytes(bytes(data))
        self.assert_rejected("ZIP64")

    def test_failed_content_check_keeps_dest(self):
        self.make([(self.NAME, zipfile.ZIP_STORED, b"x")])
        self.assert_rejected("faltan", check=self.bt.check_contents)


class Lote5ClosureTests(unittest.TestCase):
    def sdk(self, layout):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for version, tools in layout.items():
            path = Path(folder.name, "build-tools", version)
            path.mkdir(parents=True)
            for tool in tools:
                (path / (tool + ".exe")).write_bytes(b"x")
        return Path(folder.name)

    def test_templates_never_mix_build_tools(self):
        root = self.sdk({"35.0.0": ["aapt2"], "34.0.0": ["d8"]})
        with self.assertRaises(SystemExit) as caught:
            load_build_template().find_build_tools(root)
        for text in ("35.0.0: falta d8", "34.0.0: falta aapt2"):
            self.assertIn(text, str(caught.exception))

    def test_templates_prefer_target_sdk_folder(self):
        for layout, expected in (({"35.0.0": ["aapt2"], "34.0.0": ["aapt2", "d8"]}, "34.0.0"),
                                 ({"35.0.0": ["aapt2", "d8"], "34.0.0": ["aapt2", "d8"]}, "34.0.0"),
                                 ({"35.0.0": ["aapt2", "d8"], "34.0.0": ["d8"]}, "35.0.0")):
            with self.subTest(layout):
                tools = load_build_template().find_build_tools(self.sdk(layout))
                self.assertEqual([Path(t).parent.name for t in tools], [expected, expected])

    def test_protocol_relative_is_external(self):
        self.assertEqual(main.external_warning(["//cdn.example.com/a.png"]), [main.EXTERNAL_WARNING])
        self.assertEqual(main.external_warning(["/a.png", "a//b.png", "//", "http://x.test/a"]), [])
        page = b'<img src="//cdn.example.com/a.png">'
        report = main.validate_source("html", "a.html", page, "com.a.b")
        self.assertIn(main.EXTERNAL_WARNING, report["warnings"])
        front = Path(release.ROOT, "frontend", "index.html").read_text("utf-8")
        marker = re.search(r"indexOf\('(recursos externos[^']*)'\)", front)[1]
        self.assertIn(marker, main.EXTERNAL_WARNING)  # frontend y backend hablan del mismo texto


def aligned_apk(offset_mod=0, extra_entries=(), method=zipfile.ZIP_STORED):
    """APK sintético cuyo resources.arsc empieza en un byte con ese resto módulo 4."""
    name = "resources.arsc"
    for padding in range(8):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo(name)
            info.compress_type, info.extra = method, struct.pack("<HH", 0xFFFF, padding) + b"\0" * padding
            zf.writestr(info, b"tabla de recursos")
            for entry in extra_entries:
                zf.writestr(entry, b"x")
        if (30 + len(name) + 4 + padding) % 4 == offset_mod:
            return buf.getvalue()


class AuthLimitTests(unittest.TestCase):
    def setUp(self):
        for patcher in (patch.object(main, "ACCESS_TOKEN", "correcto"), patch.object(main, "AUTH_FAILURES", {}),
                        patch.object(main, "AUTH_OVERFLOW", []), patch.object(main, "AUTH_MAX_TRACKED", 8),
                        patch.object(main, "AUTH_OVERFLOW_MAX", 3)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def login(self, ip, token="mal"):
        handler = main.Handler.__new__(main.Handler)
        handler.client_address, handler.send = (ip, 1), MagicMock()
        try:
            handler.login({"token": token})
        except main.HTTPError as exc:
            return exc.status
        return handler.send.call_args[0][0]

    def fill(self):
        for n in range(main.AUTH_MAX_TRACKED - 1):
            self.assertEqual(self.login(f"10.0.0.{n}"), 401)

    def test_map_never_exceeds_limit(self):
        for n in range(50):
            self.login(f"10.0.{n}.1")
            self.assertLessEqual(len(main.AUTH_FAILURES), main.AUTH_MAX_TRACKED)
        self.login("127.0.0.1")  # su hueco está reservado
        self.assertEqual(len(main.AUTH_FAILURES), main.AUTH_MAX_TRACKED)
        self.assertIn("127.0.0.1", main.AUTH_FAILURES)

    def test_expired_entries_leave_on_next_attempt(self):
        old = time.monotonic() - main.AUTH_WINDOW - 1
        main.AUTH_FAILURES.update({"10.1.1.1": [old], "10.1.1.2": [old]})
        main.AUTH_OVERFLOW.extend([old, old])
        self.assertEqual(self.login("10.9.9.9", "correcto"), 200)
        self.assertEqual((main.AUTH_FAILURES, main.AUTH_OVERFLOW), ({}, []))

    def test_known_ip_keeps_its_block(self):
        self.assertEqual([self.login("10.0.0.0") for _ in range(6)], [401] * 5 + [429])
        for n in range(1, 40):
            self.login(f"10.0.1.{n}")
        self.assertEqual(self.login("10.0.0.0", "correcto"), 429)

    def test_overflow_is_shared_and_bounded(self):
        self.fill()
        self.assertEqual([self.login(f"10.2.0.{n}") for n in range(6)], [401] * 3 + [429] * 3)
        self.assertEqual((len(main.AUTH_FAILURES), len(main.AUTH_OVERFLOW)), (7, 3))
        self.assertEqual(self.login("10.3.0.1", "correcto"), 429)  # saturado: no se prueban tokens
        self.assertEqual(self.login("10.0.0.1", "correcto"), 200)  # las ya registradas siguen

    def test_valid_login_does_not_consume_quota(self):
        self.fill()
        for _ in range(10):
            self.assertEqual(self.login("10.4.0.1", "correcto"), 200)
        self.assertEqual((len(main.AUTH_FAILURES), main.AUTH_OVERFLOW), (7, []))

    def test_loopback_ignores_saturated_bucket(self):
        self.fill()
        for n in range(5):
            self.login(f"10.5.0.{n}")
        self.assertEqual(self.login("127.0.0.1", "correcto"), 200)
        self.assertEqual([self.login("127.0.0.1") for _ in range(6)], [401] * 5 + [429])
        self.assertEqual(len(main.AUTH_OVERFLOW), 3)


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.bt = load_build_template()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_real_data_offset(self):
        for mod in (0, 2):
            data = aligned_apk(mod)
            offset = self.bt.resources_offset(data)
            self.assertEqual((offset % 4, data[offset:offset + 17]), (mod, b"tabla de recursos"))
            path = self.folder / f"{mod}.apk"
            path.write_bytes(data)
            if mod:
                for check, value in ((self.bt.check_alignment, path), (release.check_alignment, data)):
                    with self.assertRaisesRegex(ValueError, "mod 4 = 2"):
                        check(value)
            else:
                self.bt.check_alignment(path)
                release.check_alignment(data)

    def test_compressed_resources_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "comprimido"):
            release.check_alignment(aligned_apk(0, method=zipfile.ZIP_DEFLATED))

    def rewrite(self, fake_zipalign):
        source, dest = self.folder / "linked.apk", self.folder / "base.apk"
        source.write_bytes(aligned_apk(2))
        dest.write_bytes(b"anterior")
        commands = []

        def run(cmd):
            commands.append([str(c) for c in cmd])
            fake_zipalign(commands[-1])

        try:
            with patch.object(self.bt, "run", run):
                self.bt.rewrite_apk(source, dest, zipalign="zipalign")
        finally:
            self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["base.apk", "linked.apk"])
        return dest.read_bytes(), commands

    def test_rewrite_aligns_and_checks(self):
        def good(cmd):
            if "-f" in cmd:
                Path(cmd[-1]).write_bytes(aligned_apk(0))
        data, commands = self.rewrite(good)
        self.assertEqual(data, aligned_apk(0))
        self.assertEqual([c[1:-1] for c in commands][0][:3], ["-f", "-p", "4"])
        self.assertEqual(commands[1][1:4], ["-c", "-v", "4"])

    def test_failures_keep_previous_apk(self):
        def fails(cmd):
            sys.exit("Falló: zipalign")

        def leaves_unaligned(cmd):
            if "-f" in cmd:
                Path(cmd[-1]).write_bytes(aligned_apk(2))

        for fake, error in ((fails, SystemExit), (leaves_unaligned, ValueError)):
            with self.subTest(fake.__name__):
                with self.assertRaises(error):
                    self.rewrite(fake)
                self.assertEqual((self.folder / "base.apk").read_bytes(), b"anterior")


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        self.bt = load_build_template()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def install(self, version, tools=("aapt2", "d8", "zipalign")):
        path = self.root / "build-tools" / version
        path.mkdir(parents=True)
        for tool in tools:
            (path / (tool + ".exe")).write_bytes(b"x")

    def choose(self, allow=False, jdk=17):
        with patch.object(self.bt, "javac_major", return_value=jdk), \
                patch.object(self.bt, "javac_version", return_value=f"javac {jdk}.0.1"), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            tools = self.bt.choose_toolchain(self.root, str(self.root / "jdk" / "bin" / "javac"), allow)
        return [Path(t).parent.name for t in tools], out.getvalue()

    def test_exact_reference_wins_over_newer_patch(self):
        self.install("34.0.0")
        self.install("34.0.1")
        folders, out = self.choose()
        self.assertEqual(folders, ["34.0.0"] * 3)
        self.assertIn("javac 17.0.1", out)
        self.assertIn("Build-Tools: 34.0.0", out)
        self.assertNotIn("AVISO", out)

    def test_missing_reference_needs_the_flag(self):
        self.install("35.0.0")
        with self.assertRaisesRegex(SystemExit, "34.0.0"):
            self.choose()
        folders, out = self.choose(allow=True)
        self.assertEqual(folders, ["35.0.0"] * 3)
        self.assertIn("AVISO", out)

    def test_other_jdk_needs_the_flag(self):
        self.install("34.0.0")
        with self.assertRaisesRegex(SystemExit, "JDK 17"):
            self.choose(jdk=21)
        self.assertIn("AVISO", self.choose(allow=True, jdk=21)[1])

    def test_partial_folders_are_never_mixed(self):
        self.install("34.0.0", ("aapt2", "d8"))
        self.install("33.0.0", ("zipalign",))
        for allow in (False, True):
            with self.subTest(allow=allow), self.assertRaisesRegex(SystemExit, "zipalign"):
                self.choose(allow=allow)

    def test_cli_flag(self):
        for argv, expected in (([], False), (["--allow-other-versions"], True)):
            build = MagicMock()
            self.bt.run_cli(build, argv)
            build.assert_called_once_with(expected)
        with self.assertRaises(SystemExit):
            self.bt.run_cli(MagicMock(), ["--otra"])


class InventoryTests(unittest.TestCase):
    def project(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name in release.EXPECTED_FILES:
            Path(root, name).parent.mkdir(parents=True, exist_ok=True)
            data = aligned_apk() if name.endswith("base.apk") else b"x"
            Path(root, name).write_bytes(data)
        Path(root, "backend/main.py").write_text('VERSION = "9.9"\n', encoding="utf-8")
        final = root / "dist" / "apkit_v9.9.zip"
        final.parent.mkdir()
        final.write_bytes(b"anterior")
        return root, final

    def fails(self, root, final, pattern):
        with patch.object(release, "ROOT", root), self.assertRaisesRegex(ValueError, pattern):
            release.build()
        self.assertEqual(final.read_bytes(), b"anterior")
        self.assertEqual(list(final.parent.iterdir()), [final])

    def test_inventory_matches_the_real_project(self):
        self.assertEqual(len(release.EXPECTED_FILES), 27)
        for name in release.EXPECTED_FILES:
            self.assertTrue(Path(release.ROOT, name).is_file(), name)

    def test_git_folder_is_not_packaged(self):
        root, final = self.project()
        Path(root, ".git").mkdir()
        Path(root, ".git/HEAD").write_text("ref", encoding="utf-8")
        Path(root, "debug.log").write_text("x", encoding="utf-8")
        with patch.object(release, "ROOT", root):
            release.build()
        with zipfile.ZipFile(final) as zf:
            self.assertEqual(len(zf.namelist()), 27)

    def test_complete_project_is_packaged(self):
        root, final = self.project()
        with patch.object(release, "ROOT", root):
            release.build()
        with zipfile.ZipFile(final) as zf:
            self.assertEqual(len(zf.namelist()), 27)

    def test_unexpected_file_in_included_folder(self):
        root, final = self.project()
        Path(root, "templates/pdf-base/src/notas.txt").write_bytes(b"x")
        self.fails(root, final, "sobra templates/pdf-base/src/notas.txt")

    def test_missing_file(self):
        root, final = self.project()
        Path(root, "backend/java_source.py").unlink()
        self.fails(root, final, "falta backend/java_source.py")

    def test_name_collision(self):
        root, final = self.project()
        other = Path(root, "backend/Main.py")
        if other.exists():
            self.skipTest("sistema de archivos sin distinción de mayúsculas")
        other.write_bytes(b"x")
        self.fails(root, final, "colisión")

    def test_unaligned_apk_needs_the_flag(self):
        root, final = self.project()
        Path(root, "templates/webview-base/base.apk").write_bytes(aligned_apk(2))
        self.fails(root, final, "webview-base/base.apk: resources.arsc")
        with patch.object(release, "ROOT", root), patch("sys.stderr", new_callable=io.StringIO) as err:
            release.build(allow_unaligned=True)
        self.assertIn("AVISO", err.getvalue())
        self.assertNotEqual(final.read_bytes(), b"anterior")


if __name__ == "__main__":
    unittest.main()
