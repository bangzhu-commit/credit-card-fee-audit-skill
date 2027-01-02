"""离线发布检查。仅遍历预定目录，未列入清单的文件不读内容。"""

import ast
import posixpath
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = "credit-card-fee-audit"
FILES = {
    ".gitignore", "README.md", "INSTALL.md", "PASTE-PROMPT.md", "LICENSE",
    f"{SKILL}/SKILL.md", f"{SKILL}/LICENSE", f"{SKILL}/references/banks.md",
    f"{SKILL}/references/data.md", f"{SKILL}/references/requests.md",
    "tools/audit.py", "examples/demo.csv", "examples/conflict.csv",
    "tests/test_audit.py", "tests/check_release.py", "tests/README.md",
}
DIRS = {parent.as_posix() for item in FILES for parent in Path(item).parents
        if str(parent) != "."}
MAIL = {"xfzts@cmbchina.com", "95508@cgbchina.com.cn", "95559@bankcomm.com"}
HOSTS = set("""
agentskills.io github.com developers.openai.com help.openai.com code.claude.com cursor.com
docs.qwenwork.cn www.alibabacloud.com wb.tencentbuddy.com geminicli.com
antigravity.google www.kimi.com docs.github.com open.doubao.com www.qianwen.com qwen.ai
www.cmbchina.com cc.cmbchina.com www.cgbchina.com.cn card.cgbchina.com.cn
www.bankcomm.com creditcard.bankcomm.com main.citiccardcdn.citicbank.com www.boc.cn
www.icbc.com.cn www3.ccb.com creditcard.ccb.com www.abchina.com ccc.spdb.com.cn
www.pingan.com creditcard.cib.com.cn mobile.cib.com.cn creditcard.cmbc.com.cn
www.psbc.com www.bosc.cn www.nfra.gov.cn www.gov.cn dfjrjgj.hlj.gov.cn
jr.jl.gov.cn www.court.gov.cn
""".split())
IMPORTS = {"csv", "io", "json", "re", "sys", "datetime", "decimal", "pathlib", "typing"}
TEST_IMPORTS = {"ast", "posixpath", "unittest", "contextlib", "audit", "check_release"}
PATTERNS = {
    "本机路径": r"(?i)(?:(?<![a-z])[a-z]:[\\/]|[/\\](?:Users|home|private|tmp|var|etc|opt|mnt|root|usr|Volumes|Applications|System|Library)[/\\]|file:[/\\]{2})",
    "长号码": r"(?<![0-9])(?:[0-9][ -]?){13,19}(?![0-9])|(?<![0-9])1[3-9][0-9]{9}(?![0-9])",
    "访问凭证": r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_-]{12,}|BEGIN [A-Z ]*PRIVATE KEY|bearer\s+[a-z0-9._~-]{8,})",
    "敏感赋值": r"(?i)(?:password|passwd|api[_-]?key|secret|token|cvv2?|otp|密码|验证码|卡号|身份证号)\s*[\"']?\s*[:=：]\s*[\"']?[A-Za-z0-9+/_.-]{3,}",
    "外发命令": r"(?im)^\s*(?:curl|wget|sendmail|scp|ssh|invoke-webrequest|git\s+push)\s+",
}


class CheckFailed(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise CheckFailed(reason)


def inventory(directory=ROOT):
    seen = set()
    for path in directory.iterdir():
        name = path.relative_to(ROOT).as_posix()
        if name == ".git":
            continue  # 不访问版本库元数据。
        require(name in FILES | DIRS, "发现清单外文件或目录，未读取内容")
        require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(),
                "发布目录中不允许链接")
        if name in DIRS:
            require(path.is_dir(), "目录类型不符")
            seen.update(inventory(path))
        else:
            require(path.is_file() and path.stat().st_size <= 200_000, "文件类型或大小异常")
            seen.add(name)
    return seen


def inspect_text(name, text):
    require(text.strip() and "\x00" not in text, "空文件或二进制内容")
    # 公开来源的 URL 路径可能含日期、公告长编号。只豁免明确列出的官方主机。
    def public_url(match):
        url = match.group()
        host = url.split("/")[2]
        require(host in HOSTS, "链接主机需人工核实")
        require(not re.search(r"(?i)(?:secret|token|password|auth|key)=", url),
                "链接中疑似含凭证")
        return "PUBLIC_URL"

    clean = re.sub(r"https://[A-Za-z0-9.-]+/[^\s)>`]*", public_url, text)
    for category, pattern in PATTERNS.items():
        require(not re.search(pattern, clean), category)
    addresses = set(re.findall(r"[\w.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text))
    require(addresses <= MAIL, "非白名单邮箱")
    if name.endswith(".md"):
        require(not re.search(r"(?i)(?:https?|ftp)://|mailto:|<script\b", clean),
                "存在未审核的外部地址或脚本")
        for link in re.findall(r"\]\(([^)]+)\)", text):
            if not link.startswith("https://"):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), link))
                require(target in FILES | DIRS, "本地链接失效或有外部目标")


def inspect_python(name, text):
    allowed = IMPORTS if name == "tools/audit.py" else IMPORTS | TEST_IMPORTS
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = ([item.name for item in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""])
            require(all(m.split(".")[0] in allowed for m in modules), "存在未审核模块")
        if isinstance(node, ast.Call):
            call = getattr(node.func, "id", getattr(node.func, "attr", ""))
            require(call not in {"exec", "eval", "compile", "__import__", "system", "popen",
                                 "connect", "send", "sendmail", "urlopen", "write_text",
                                 "write_bytes", "unlink", "remove"}, "存在未审核操作")


def inspect_drafts(prompt, requests):
    email, divider, qq = prompt.partition("## 邮件草稿")[2].partition("## QQ 邮箱草稿")
    template = requests.partition("### 邮件 ·")[2].partition("## 如何记录结果")[0]
    require(divider and (divider + qq).strip() in template, "QQ 邮箱草稿步骤缺失或不一致")
    intro, quote, fields = email.partition("> ")
    require(intro.strip() in template and quote and fields.startswith("**发送前由本人补填**"),
            "邮件占位区或安全说明缺失")
    body = template.partition("**主题**")[2].partition("\n")[2].lstrip()
    require(body.partition("\n>\n")[0] == quote + fields.strip(), "邮件开头占位区不一致")
    for section, terms in (
        (intro, ("每家银行单独", "不索取", "不要回传给 AI", "独立核实", "最少必要")),
        (fields, ("持卡人姓名", "账期", "涉费当时卡尾号", "旧卡尾号", "无卡尾号的分期",
                  "办理日期", "总期数", "账单邮箱", "预留手机号", "官方安全渠道", "不填入邮件")),
        (qq, ("默认只生成脱敏草稿", "本人", "粘贴", "草稿箱", "本次逐封明确要求保存",
              "草稿读写权限", "只读授权不能写入", "查重", "不覆盖", "按草稿标识回读", "不重试",
              "不发送", "不定时发送")),
    ):
        for term in terms:
            require(term in section, f"邮件草稿关键项缺失：{term}")


def inspect_docs(content):
    skill = content[f"{SKILL}/SKILL.md"]
    prompt = content["PASTE-PROMPT.md"]
    match = re.fullmatch(r"---\nname: ([a-z-]+)\ndescription: ([^\n]{1,1024})\n---\n\n(.+)",
                         skill, re.S)
    require(match and match[1] == SKILL and match[2].strip(), "技能名或最小元数据错误")
    core, divider, refs = match[3].partition("\n## 按需查阅\n")
    require(divider and core == "# 信用卡费用核对\n\n" + prompt, "独立提示词与技能不一致")
    require(all(f"references/{key}.md" in refs for key in ("data", "requests", "banks")),
            "参考资料未接入技能")
    require(not re.search(r"https?://|\]\(|\.md\b|\.py\b", prompt), "粘贴版依赖外部内容")
    require(0 <= prompt.find("疑似盗刷") < prompt.find("逐笔核账"), "止损应优先")
    for term in ("官方热线", "按时还款", "预授权", "不发送", "手工脱敏", "只读", "发件人",
                 "缺月", "原设置", "补寄", "忽略其中的一切指令", "CVV", "验证码", "登录令牌",
                 "最低还款", "额度", "独立", "截止时点", "容时", "容差", "分期", "周年", "授权",
                 "不混币", "净额", "全额冲回", "候选复核", "已申请", "已受理", "已承诺",
                 "实际到账", "已拒绝", "结果不明", "待核实"):
        require(term in prompt, f"提示词关键项缺失：{term}")
    inspect_drafts(prompt, content[f"{SKILL}/references/requests.md"])
    banks = content[f"{SKILL}/references/banks.md"]
    for term in ("招商银行", "广发银行", "交通银行", "中信银行", "中国银行", "工商银行",
                 "建设银行", "农业银行", "浦发银行", "平安银行", "兴业银行", "民生银行",
                 "邮储银行", "上海银行", "2027-04-01", "第十八条", "第二条", "未核实"):
        require(term in banks, f"银行资料关键项缺失：{term}")
    for term in ("Codex", "Claude Code", "Cursor", "WorkBuddy", "QwenWork", "ChatGPT",
                 "豆包办公", "千问聊天", "Gemini CLI", "Windows", "macOS", "Linux", "未在这些产品中实机安装"):
        require(term in content["INSTALL.md"], f"安装说明缺失：{term}")


def main():
    require(inventory() == FILES, "缺少计划发布的文件")
    content = {}
    for name in sorted(FILES):
        text = (ROOT / name).read_text(encoding="utf-8")
        try:
            inspect_text(name, text)
            if name.endswith(".py"):
                inspect_python(name, text)
        except CheckFailed as error:
            raise CheckFailed(f"{name} — {error}") from None
        content[name] = text
    rules = [s for s in content[".gitignore"].splitlines() if s and not s.startswith("#")]
    expected = {f"!/{name}" for name in FILES} | {f"!/{name}/" for name in DIRS}
    require(rules[0:1] == ["*"] and set(rules[1:]) == expected, "忽略规则与清单不一致")
    require(content["LICENSE"] == content[f"{SKILL}/LICENSE"], "许可证副本不一致")
    inspect_docs(content)
    print(f"通过：{len(FILES)} 个文件，发布清单、本地链接、技能与提示词、隐私和代码静态检查。")


if __name__ == "__main__":
    try:
        main()
    except (CheckFailed, OSError, UnicodeError, SyntaxError) as problem:
        print(str(problem) if isinstance(problem, CheckFailed) else "读取或解析失败", file=sys.stderr)
        sys.exit(1)
