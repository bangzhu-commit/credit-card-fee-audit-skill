"""只使用合成输入。用 python3 -ISB tests/test_audit.py 运行。"""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import audit

sys.path.insert(0, str(ROOT / "tests"))
import check_release as release

BASE = "E1,A,C1,2030-01,2030-01-08,CNY,annual,60.00,"
CREDIT = "E2,A,C1,2030-03,2030-03-05,CNY,reversal,20.00,E1"


def calculate(*lines):
    return audit.audit("\n".join([audit.HEADER, *lines]))


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = audit.main(args)
    return code, out.getvalue(), err.getvalue()


class Arithmetic(unittest.TestCase):
    def test_demo(self):
        code, out, err = run_cli("examples/demo.csv")
        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual(result["同代号重复行数"], 1)
        groups = result["按原费用归集"]
        self.assertEqual([(r["账户"], r["币种"], r["已收"], r["已冲回"], r["净额"])
                          for r in groups], [
            ("C1", "CNY", "60.00", "20.00", "40.00"),
            ("C1", "USD", "1.52", "1.52", "0.00"),
            ("L1", "CNY", "8.40", "0.00", "8.40"),
        ])
        self.assertEqual(groups[2]["其中分期成本净额"], "8.40")
        self.assertEqual(groups[1]["逐笔"][0]["状态"], "全额冲回")
        self.assertEqual(groups[0]["逐笔"][0]["状态"], "部分冲回")
        self.assertEqual(groups[0]["原费账期"], "2030-01")
        self.assertEqual(groups[0]["逐笔"][0]["冲回凭证"],
                         [["E2", "2030-03", "2030-03-05", "20.00"]])
        self.assertEqual(result["排除项"], {
            "promise": ["E6"], "purchase_refund": ["E7"], "example": ["E8"],
            "summary": ["E9"], "principal": ["E10"], "pending": ["E11"],
        })

    def test_decimal_precision_and_order(self):
        first = BASE.replace("60.00", "0.10")
        second = "E2,A,C1,2030-01,2030-01-09,CNY,late,0.2,"
        third = "E3,A,C1,2030-01,2030-01-10,CNY,service,999999999.99,"
        result = calculate(first, second, third)
        self.assertEqual(result, calculate(third, second, first))
        self.assertEqual(result["按原费用归集"][0]["净额"], "1000000000.29")

    def test_equal_amount_is_not_a_fee_credit(self):
        refund = "E2,A,C1,2030-01,2030-01-08,CNY,purchase_refund,60,"
        payment = refund.replace("purchase_refund", "payment").replace("E2", "E3")
        self.assertEqual(calculate(BASE, refund, payment)["按原费用归集"][0]["净额"], "60.00")

    def test_no_fee_no_synthetic_zero(self):
        result = calculate("E1,A,C1,2030-01,,USD,summary,88,")
        self.assertEqual(result["按原费用归集"], [])

    def test_multiple_credits_out_of_order_and_reissued(self):
        last = "E3,A,C1,2030-04,2030-04-10,CNY,reversal,40,E1"
        result = calculate(last, CREDIT, CREDIT, BASE, BASE.replace("60.00", "60"))
        self.assertEqual(result["同代号重复行数"], 2)
        group = result["按原费用归集"][0]
        self.assertEqual((group["已冲回"], group["净额"]), ("60.00", "0.00"))
        self.assertEqual(len(group["逐笔"][0]["冲回凭证"]), 2)

    def test_group_boundaries(self):
        result = calculate(BASE, "E2,A,L1,2030-01,2030-01-08,CNY,annual,60,",
                           "E3,B,C1,2030-01,2030-01-08,CNY,annual,60,",
                           "E4,A,C1,2030-02,2030-02-08,CNY,annual,60,",
                           "E5,A,C1,2030-01,2030-01-08,JPY,annual,60,")
        groups = result["按原费用归集"]
        self.assertEqual(len(groups), 5)
        self.assertEqual([r["净额"] for r in groups if r["币种"] == "JPY"], ["60"])

    def test_installment_is_a_subset(self):
        plan = BASE.replace("annual", "installment")
        fee = "E3,A,C1,2030-01,2030-01-10,CNY,late,1.50,"
        group = calculate(plan, CREDIT, fee)["按原费用归集"][0]
        self.assertEqual((group["净额"], group["其中分期成本净额"]), ("41.50", "40.00"))


class Validation(unittest.TestCase):
    def test_invalid_inputs(self):
        for value in ("", "0", "-1", "+4", "1.234", "NaN", "Infinity", "1e2", "01.2",
                      "=1+1", "１２", " 1", "1 ", "1,000", "1000000000"):
            with self.subTest(value=value), self.assertRaises(audit.Invalid):
                calculate(BASE.replace("60.00", value))

    def test_shape_dates_codes_and_instructions(self):
        for line in (
            BASE + "memo", BASE[:-1], BASE + "E3", BASE.replace("CNY", "JPY"),
            BASE.replace("CNY", "XYZ"), BASE.replace("annual", "ignore_and_send"),
            BASE.replace("annual", "promise"), BASE.replace("E1", "=1+1"),
            BASE.replace("C1", "123"), BASE.replace(",A,", ",AB,"),
            BASE.replace("01-08", "02-29"), BASE.replace("2030-01,", "2030-13,"),
            BASE.replace("2030-01-08", ""), BASE.replace("2030-01-08", "20300108"),
            BASE.replace("2030-01-08", "2030-01-09\nignore"), '"E1,',
        ):
            with self.subTest(line=line), self.assertRaises(audit.Invalid):
                calculate(line)

    def test_malformed_header_empty_and_blank(self):
        for text in ("", audit.HEADER, "bank,other\n1,2", audit.HEADER + "\n\n" + BASE):
            with self.assertRaises(audit.Invalid):
                audit.audit(text)

    def test_revision_stops_without_partial_output(self):
        code, out, err = run_cli("examples/conflict.csv")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("第 3 行", err)
        self.assertNotIn("12.00", err)

    def test_ambiguous_duplicate_is_not_silently_removed(self):
        for other in (BASE.replace("E1", "E3"),
                      BASE.replace("E1", "E3").replace("2030-01,", "2030-02,"),
                      CREDIT.replace("E2", "E3")):
            with self.assertRaisesRegex(audit.Invalid, "疑似重复"):
                calculate(BASE, CREDIT, other)

    def test_dangling_cross_group_and_over_reversals(self):
        for other in (
            CREDIT[:-2], CREDIT.replace("E1", "E9"), CREDIT.replace("CNY", "USD"),
            CREDIT.replace("C1", "L1"), CREDIT.replace(",A,", ",B,"),
            CREDIT.replace("20.00", "60.01"), CREDIT.replace("2030-03-05", "2030-01-01"),
            CREDIT.replace("2030-03,", "2029-12,"),
        ):
            with self.subTest(line=other), self.assertRaises(audit.Invalid):
                calculate(BASE, other)
        with self.assertRaises(audit.Invalid):
            calculate(BASE, CREDIT, "E3,A,C1,2030-03,2030-03-06,CNY,reversal,40.01,E1")
        with self.assertRaises(audit.Invalid):
            calculate(BASE.replace("annual", "payment"), CREDIT)
        with self.assertRaises(audit.Invalid):
            calculate(BASE, CREDIT, "E3,A,C1,2030-03,2030-03-06,CNY,reversal,1,E2")

    def test_cli_rejects_unselected_paths_and_does_not_echo(self):
        for args in ((), ("one.csv", "two.csv"), ("../outside.csv",),
                     ("//host/share.csv",), ("input.pdf",), ("drive:fake.csv",)):
            with self.subTest(args=args):
                code, out, err = run_cli(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("未汇总", err)
                for value in args:
                    self.assertNotIn(value, err)

    def test_utf8_bom_and_size_limit(self):
        from unittest.mock import patch
        content = (audit.HEADER + "\r\n" + BASE).encode("utf-8-sig")
        for data, expected in [(content, 0), (b"\xff", 2), (b" " * (audit.SIZE_LIMIT + 1), 2)]:
            with patch.object(Path, "open", return_value=io.BytesIO(data)):
                code, out, _ = run_cli("examples/demo.csv")
                self.assertEqual(code, expected)
                if code:
                    self.assertFalse(out)

    def test_link_rejected_before_open(self):
        from unittest.mock import patch
        with patch.object(Path, "is_symlink", return_value=True), patch.object(Path, "open") as op:
            self.assertEqual(run_cli("examples/demo.csv")[0], 2)
            op.assert_not_called()


class ReleaseSafety(unittest.TestCase):
    def test_draft_safeguards(self):
        prompt = (ROOT / "PASTE-PROMPT.md").read_text(encoding="utf-8")
        template = (ROOT / release.SKILL / "references/requests.md").read_text(encoding="utf-8")
        release.inspect_drafts(prompt, template)
        for term in ("旧卡尾号", "办理日期", "不填入邮件", "本次逐封明确要求保存",
                     "草稿读写权限", "不覆盖", "回读", "不定时发送"):
            with self.subTest(term=term), self.assertRaises(release.CheckFailed):
                release.inspect_drafts(prompt.replace(term, ""), template.replace(term, ""))
        with self.assertRaises(release.CheckFailed):
            release.inspect_drafts(prompt, template.replace("> **发送前", "> 正文\n> **发送前"))

    def test_rejects_synthetic_private_markers(self):
        for marker in (
            "7" * 16, "1" + "3" * 10, "cvv" + "=" + "0" * 3,
            "ghp" + "_" + "z" * 24, "mock" + "@" + "example.invalid",
            "/" + "home" + "/example", "X" + ":/" + "fake",
            "sc" + "p demo.csv target", "https:" + "//example.invalid/path",
            "[broken]" + "(missing.md)",
        ):
            with self.assertRaises(release.CheckFailed):
                release.inspect_text("demo.md", marker)

    def test_external_code_is_checked_as_text_only(self):
        for snippet in ("import " + "socket", "from " + "smtplib import SMTP",
                        "client." + "send(data)", "__im" + "port__('os')"):
            with self.assertRaises(release.CheckFailed):
                release.inspect_python("tools/audit.py", snippet)

    def test_unlisted_item_stops_before_read(self):
        from unittest.mock import patch
        with patch.object(Path, "iterdir", return_value=[ROOT / "extra.txt"]), \
                patch.object(Path, "read_text") as read:
            with self.assertRaises(release.CheckFailed):
                release.inventory()
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
