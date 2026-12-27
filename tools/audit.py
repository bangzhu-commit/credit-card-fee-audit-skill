"""仅核算本人已分类的脱敏明细。使用标准库，读取一份本地 CSV，向终端输出。"""

import csv
import io
import json
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

HEADER = "entry,issuer,account,period,posted,currency,kind,amount,ref"
FEES = {"annual", "interest", "late", "service", "installment"}
UNPOSTED = {"summary", "example", "promise", "pending"}
EXCLUDED = UNPOSTED | {"payment", "purchase_refund", "principal"}
CURRENCIES = {"CNY", "USD", "HKD", "EUR", "GBP", "JPY", "AUD", "CAD", "SGD"}
SIZE_LIMIT = 2 * 1024 * 1024
ZERO = Decimal("0")


class Invalid(ValueError):
    """只报告记录位置及原因，不回显输入。"""


class Row(NamedTuple):
    entry: str
    issuer: str
    account: str
    period: str
    posted: str
    currency: str
    kind: str
    amount: Decimal
    ref: str

    @property
    def group(self):
        return self.issuer, self.account, self.currency, self.period


def parse_row(fields):
    if len(fields) != 9:
        raise Invalid("字段数应为 9")
    entry, issuer, account, period, posted, currency, kind, amount, ref = fields
    if not (re.fullmatch(r"E[1-9][0-9]{0,5}", entry)
            and re.fullmatch(r"[A-Z]", issuer)
            and re.fullmatch(r"[CL][1-9][0-9]{0,2}", account)):
        raise Invalid("请使用约定的匿名代号")
    if currency not in CURRENCIES or kind not in FEES | EXCLUDED | {"reversal"}:
        raise Invalid("不支持的币种或类别")
    if not re.fullmatch(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])", period):
        raise Invalid("账期格式应为 YYYY-MM")
    if kind in UNPOSTED:
        if posted:
            raise Invalid("非入账记录应留空入账日")
    else:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", posted):
                raise ValueError
            date.fromisoformat(posted)
        except ValueError:
            raise Invalid("请核对入账日 YYYY-MM-DD") from None
    if kind == "reversal":
        if not re.fullmatch(r"E[1-9][0-9]{0,5}", ref):
            raise Invalid("冲回须明确关联原费用")
    elif ref:
        raise Invalid("只有费用冲回可填写 ref")
    pattern = r"(?:0|[1-9][0-9]{0,8})"
    if currency != "JPY":
        pattern += r"(?:\.[0-9]{1,2})?"
    if not re.fullmatch(pattern, amount) or Decimal(amount) <= ZERO:
        raise Invalid("金额须为正数，核对整数位及币种精度")
    return Row(entry, issuer, account, period, posted, currency, kind, Decimal(amount), ref)


def parse(text):
    rows, signatures = {}, set()
    repeats = 0
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        if next(reader, None) != HEADER.split(","):
            raise Invalid("请使用规定表头")
        for fields in reader:
            try:
                row = parse_row(fields)
                if row.entry in rows:
                    if rows[row.entry] != row:
                        raise Invalid("同一代号内容冲突，请查补寄或修订版")
                    repeats += 1
                    continue
                # 跨账期重复展示也可能指向同一笔，不自动合并不同代号。
                if row.kind not in EXCLUDED:
                    signature = (row.issuer, row.account, row.posted, row.currency,
                                 row.kind, row.amount, row.ref)
                    if signature in signatures:
                        raise Invalid("不同代号的明细疑似重复，请人工逐笔复核")
                    signatures.add(signature)
                rows[row.entry] = row
            except Invalid as error:
                raise Invalid(f"第 {reader.line_num} 行：{error}") from None
    except csv.Error:
        raise Invalid("CSV 格式异常") from None
    if not rows:
        raise Invalid("缺少数据行")
    return rows, repeats


def audit(text):
    rows, repeats = parse(text)
    credits, skipped = {}, {}
    for row in rows.values():
        if row.kind in EXCLUDED:
            skipped.setdefault(row.kind, []).append(row.entry)
        if row.kind != "reversal":
            continue
        original = rows.get(row.ref)
        if not original or original.kind not in FEES or row.group[:3] != original.group[:3]:
            raise Invalid(f"{row.entry}：原费用不存在或银行、账户、币种不符")
        if row.posted < original.posted or row.period < original.period:
            raise Invalid(f"{row.entry}：冲回早于原费用，请人工复核")
        credits.setdefault(row.ref, []).append(row)

    groups = {}
    for fee in rows.values():
        if fee.kind in FEES:
            groups.setdefault(fee.group, []).append(fee)

    result = []
    for (issuer, account, currency, period), fees in sorted(groups.items()):
        def money(value):
            return format(value, ".0f" if currency == "JPY" else ".2f")

        gross = credited = installment = ZERO
        details = []
        for fee in sorted(fees):
            links = sorted(credits.get(fee.entry, []))
            paid = sum((item.amount for item in links), ZERO)
            if paid > fee.amount:
                raise Invalid(f"{fee.entry}：累计冲回超过原费用")
            net = fee.amount - paid
            gross += fee.amount
            credited += paid
            if fee.kind == "installment":
                installment += net
            status = "已收" if not paid else ("部分冲回" if net else "全额冲回")
            details.append({
                "证据": fee.entry, "类别": fee.kind, "入账": fee.posted,
                "已收": money(fee.amount), "净额": money(net), "状态": status,
                "冲回凭证": [[r.entry, r.period, r.posted, money(r.amount)] for r in links],
            })
        result.append({
            "银行": issuer, "账户": account, "币种": currency, "原费账期": period,
            "已收": money(gross), "已冲回": money(credited), "净额": money(gross - credited),
            "其中分期成本净额": money(installment), "逐笔": details,
        })
    return {"按原费用归集": result, "同代号重复行数": repeats,
            "排除项": {k: sorted(v) for k, v in sorted(skipped.items())}}


def read_local(filename):
    path = Path(filename)
    if (path.anchor or ".." in path.parts or path.suffix.lower() != ".csv"
            or filename.startswith(("/", "\\")) or ":" in filename):
        raise Invalid("请在本地数据目录内指定相对 CSV 路径")
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for p in reversed([path, *path.parents])) or not path.is_file():
        raise Invalid("仅接受普通本地文件，不支持链接")
    with path.open("rb") as source:
        data = source.read(SIZE_LIMIT + 1)
    if len(data) > SIZE_LIMIT:
        raise Invalid("文件超过 2 MiB")
    return data.decode("utf-8-sig")


def main(args):
    try:
        if len(args) != 1:
            raise Invalid("用法：audit.py 脱敏文件.csv")
        result = audit(read_local(args[0]))
    except Invalid as error:
        print(f"未汇总。{error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError, ValueError):
        print("未汇总。请检查本地文件、权限或 UTF-8 编码。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
