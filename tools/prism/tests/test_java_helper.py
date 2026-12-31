"""Exercise the real, parse-only JDK helper in a single batch."""
import base64
import os
from pathlib import Path
import re
import subprocess
import unittest

from prism.java_review import _java


HELPER = Path(__file__).resolve().parents[1] / "prism" / "PrismJava.java"


class JavaHelperTests(unittest.TestCase):
    def test_parse_and_locate_catches_without_running_input(self):
        env = {k: v for k, v in os.environ.items() if k.upper() not in {
            "CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"}}
        java = _java()
        if not java:
            self.skipTest("需要 Java 11 以上版本")
        modules = subprocess.run([java, "--list-modules"], capture_output=True, timeout=10, env=env)
        compiler = re.search(rb"(?m)^jdk\.compiler@(\d+)", modules.stdout)
        if not compiler or int(compiler[1]) < 11:
            self.skipTest("需要完整的 JDK 11 或更高版本")

        self.assertTrue(HELPER.is_file(), "缺少 PrismJava.java")
        cases = [
            ("package p;\nclass Demo { static { System.exit(9); }\n"
             "void run(){\ntry { work(); }\n\tcatch (Exception e) { ; // ignored\n ; }\n}}",
             ["REL005\t5\t2\t6"]),
            ("void run(){\r\ntry {} /*😀*/\tcatch (E e) { /* ignored */ }\r\n}",
             ["REL005\t2\t14\t2"]),
            ("try {}\ncatch (InterruptedException ex) {}\ncatch (Exception ex) {}",
             ["REL006\t2\t1\t2", "REL005\t3\t1\t3"]),
            ("try {} catch (final E | java.lang.InterruptedException e) {\n"
             " logger.warn(\"aborted\", e); return false;\n}", ["REL006\t1\t8\t3"]),
            ('String s = "try {} catch (Exception e) {}"; // catch (E e) {}\n'
             '/* try {} catch (InterruptedException e) {} */', []),
            ("try {} catch (Other.InterruptedException e) { log.warn(e); }", []),
            ("try {} catch (InterruptedException ex) { return; } finally { Thread.currentThread().interrupt(); }", []),
            ("try {} catch (InterruptedException ex) {} finally { java.lang.Thread.currentThread().interrupt(); }", []),
            ("try {} catch (InterruptedException ex) {} finally { if (ok) Thread.currentThread().interrupt(); }",
             ["REL006\t1\t8\t1"]),
            ("import my.InterruptedException; class Demo {void run(){try {} catch (InterruptedException e) {return;}}}", []),
            ("class Demo {static class InterruptedException extends Exception {} "
             "void run(){try {} catch (InterruptedException e) {return;}}}", []),
            ("try {} catch (E e) { handle(e); }", []),
            ("try {} catch (E e) {", None),
            ("catch (Exception leakedSecret) {}", None),
            ("class X { void f(){ try {} catch (E e) {} }", None),
            ("void f(){ try {} catch (E e) {}", None),
            ("try {} catch (E e) {} } void partial() {", None),
            ("try {} catch (E e) {} // trailing comment", ["REL005\t1\t8\t1"]),
        ]
        for code, anchor, rule in (
            ('if (state == "OPEN") save();', "==", "REL007"),
            ('boolean changed = "READY" != getState();', "!=", "REL007"),
            ('if ("有效" == this.state) { run(); }', "==", "REL007"),
            ('if (/*😀*/ (value) == ("yes")) run();', "==", "REL007"),
            ('try { save(); } finally { return; }', "return", "REL008"),
            ('int read(){ try { return 1; } finally { return 0; } }', "return 0", "REL008"),
        ):
            cases.append((code, [rule + "\t1\t" + str(code.index(anchor) + 1) + "\t1"]))
        for code in (
            'if ("READY".equals(state)) save();', 'if (result != null) save();',
            'if ("one" == "other") run();', 'if (a == b) run();',
            'String example = "return;"; // status == "ok"',
            'if (x /* == */ == "test") run();',
            'try { return; } finally { save(); }',
            'try { run(); } finally { Runnable x = () -> { return; }; }',
        ):
            cases.append((code, []))
        if int(compiler[1]) >= 15:
            cases.append(('String text = """\ntry {} catch (Exception e) {}\n""";', []))
        for body in [";", "return;", "return null;", "return -1;", "e.printStackTrace();",
                     'System.err.println(e.getMessage());', 'LOG.error("interrupted", e);']:
            cases.append(("try {} catch (InterruptedException e) {" + body + "}", ["REL006\t1\t8\t1"]))
        for body in ["throw e;", "throw new RuntimeException(e);", "Thread.currentThread().interrupt();",
                     "log.warn(e); Thread.currentThread().interrupt(); return;", "handle(e);",
                     "if (ok) return;", "return handle(e);", "log.warn(restore(e));"]:
            cases.append(("try {} catch (InterruptedException e) {" + body + "}", []))

        data = b"".join(base64.b64encode(code.encode()) + b"\n" for code, _ in cases)
        # A bad record must not prevent the following fragment from being checked.
        data += b"!invalid-transport!\n" + base64.b64encode(b"int value = 1;") + b"\n"
        result = subprocess.run([java, "-Xmx128m", "-Dfile.encoding=UTF-8", "--source", "11", str(HELPER)],
                                input=data, capture_output=True, timeout=15, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        expected = []
        for index, (_, findings) in enumerate(cases):
            expected.append(str(index) + ("\tSKIP" if findings is None else "\tOK"))
            expected.extend(str(index) + "\t" + hit for hit in findings or [])
        expected.extend([str(len(cases)) + "\tERROR", str(len(cases) + 1) + "\tOK"])
        self.assertEqual(result.stdout.decode("ascii").splitlines(), expected)
