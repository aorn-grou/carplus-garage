// Lance la suite de tests du logiciel dans le même Python que l'application en ligne (Pyodide)
import { loadPyodide } from "pyodide";
import fs from "node:fs";
const PUB = "/root/navigateur/public/";
const py = await loadPyodide({ indexURL: PUB + "pyodide/" });
await py.loadPackage(["hashlib", "sqlite3", "pillow", "tzdata"]);
py.unpackArchive(new Uint8Array(fs.readFileSync(PUB + "logiciel.zip")), "zip", { extractDir: "/" });
// les tests ont aussi besoin du code source des tests (non compilé dans le paquet ? on le remet)
py.FS.writeFile("/app/garage/tests.py", fs.readFileSync("/root/carplus/garage/tests.py"));
py.FS.mkdirTree("/app/donnees");
const out = py.runPython(`
import os, sys, io
sys.path.insert(0, "/app"); os.chdir("/app")
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_navigateur"
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
import django; django.setup()
from django.conf import settings as _s; _s.SYNCHRO = False   # tests de la logique du logiciel (numéros donnés localement)
from django.test.utils import get_runner
from django.conf import settings
buf = io.StringIO()
import unittest
TestRunner = get_runner(settings)
r = TestRunner(verbosity=1, interactive=False)
old = sys.stderr; sys.stderr = buf
try:
    n = r.run_tests(["garage.tests"])
finally:
    sys.stderr = old
buf.getvalue()[-6000:] + "\\nECHECS=" + str(n)
`);
console.log(out);
