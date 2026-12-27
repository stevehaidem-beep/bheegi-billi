"""微软辅助邮箱相关页面。

A) 注册后绑定：「让我们来保护你的帐户」
   #EmailAddress → #iNext → #iOttText → #iNext
   （与 manage-webui abuse_recovery 一致）

B) OAuth 冷登录验证已绑定邮箱（Fluent 新 UI）
   1. 验证你的电子邮件
      #proof-confirmation-email-input + button[data-testid=primaryButton]「发送验证码」
   2. 输入你的代码（6 格，无提交按钮，填完自动验证）
      #codeEntry-0 … #codeEntry-5
   3. 保持登录状态？
      button[data-testid=secondaryButton]「否」
"""
import time

from controllers.temp_mail import client_from_config

# --- 绑定页 ---
BACKUP_EMAIL_SELECTOR = "#EmailAddress"
VERIFY_CODE_SELECTOR = "#iOttText"
NEXT_SELECTOR = "#iNext"

# --- 冷登录：确认辅助邮箱并发码 ---
PROOF_EMAIL_INPUT = "#proof-confirmation-email-input"
PROOF_EMAIL_INPUT_BY_LABEL = 'label[for="proof-confirmation-email-input"]'

# --- 冷登录：6 格验证码（填完自动提交，无按钮）---
CODE_ENTRY_PREFIX = "codeEntry-"
CODE_ENTRY_COUNT = 6

# --- 保持登录 ---
KMSI_NO_BTN = 'button[data-testid="secondaryButton"]'


def is_protect_account_page(page):
    """保护帐户 / 绑定备用邮箱页。

    支持两种 UI：
      A) 旧：#EmailAddress（「让我们来保护你的帐户」）
      B) 新：account.live.com/interrupt/credentialaction（「添加电子邮件地址」）
    """
    try:
        url = (page.url or "").lower()
        if "credentialaction" in url or "interrupt" in url:
            return True
    except Exception:
        pass
    try:
        if page.locator(BACKUP_EMAIL_SELECTOR).count() > 0:
            try:
                if page.locator(BACKUP_EMAIL_SELECTOR).first.is_visible():
                    return True
            except Exception:
                return True
    except Exception:
        pass
    # 新页常见：任意可见 email input
    try:
        for sel in (
            'input[type="email"]',
            'input[name="EmailAddress"]',
            'input[name="email"]',
            'input[autocomplete="email"]',
        ):
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                return True
    except Exception:
        pass
    try:
        body = (page.locator("body").inner_text(timeout=600) or "")[:900]
    except Exception:
        body = ""
    body_l = body.lower()
    if any(t in body for t in (
        "保护你的帐户", "保护您的帐户", "添加电子邮件地址", "添加电子邮件",
        "Add an email", "Add email address",
    )) or "protect your account" in body_l:
        return True
    if ("电子邮件" in body or "email" in body_l) and (
        page.locator("#iShowSkip").count() > 0
        or page.locator(NEXT_SELECTOR).count() > 0
        or page.get_by_role("button", name="下一步").count() > 0
        or page.get_by_test_id("primaryButton").count() > 0
    ):
        return True
    return False


def is_ott_code_page(page):
    """旧绑定流单框验证码 #iOttText。"""
    try:
        loc = page.locator(VERIFY_CODE_SELECTOR)
        return loc.count() > 0 and loc.first.is_visible()
    except Exception:
        return False


def is_code_entry_page(page):
    """Fluent 6 格验证码页：「输入你的代码」#codeEntry-0..5。"""
    try:
        loc = page.locator(f"#{CODE_ENTRY_PREFIX}0")
        if loc.count() > 0 and loc.first.is_visible():
            return True
    except Exception:
        pass
    try:
        body = (page.locator("body").inner_text(timeout=500) or "")[:400]
        if "输入你的代码" in body or "Enter your code" in body:
            if page.locator(f"[id^='{CODE_ENTRY_PREFIX}']").count() >= 4:
                return True
    except Exception:
        pass
    return False


def is_proof_confirm_page(page):
    """登录时「验证你的电子邮件」：确认已绑定辅助邮箱并发送验证码。"""
    try:
        loc = page.locator(PROOF_EMAIL_INPUT)
        if loc.count() > 0 and loc.first.is_visible():
            return True
    except Exception:
        pass
    try:
        if page.locator(PROOF_EMAIL_INPUT_BY_LABEL).count() > 0:
            return True
    except Exception:
        pass
    try:
        body = (page.locator("body").inner_text(timeout=600) or "")[:900]
    except Exception:
        body = ""
    if any(t in body for t in ("验证你的电子邮件", "验证您的电子邮件", "Verify your email")):
        if "发送验证码" in body or "Send code" in body or "已收到代码" in body:
            return True
        # 掩码辅助邮箱提示（不绑定具体域名）
        if "or****" in body or "or*" in body or "@" in body and "发送" in body:
            return True
    return False


def is_kmsi_page(page):
    """保持登录状态？→ 是 / 否（secondaryButton）。"""
    try:
        body = (page.locator("body").inner_text(timeout=500) or "")[:500]
    except Exception:
        body = ""
    if "保持登录" in body or "Stay signed in" in body or "保持登入" in body:
        return True
    try:
        yes_btn = page.get_by_role("button", name="是")
        no_btn = page.get_by_test_id("secondaryButton")
        if yes_btn.count() > 0 and no_btn.count() > 0 and no_btn.first.is_visible():
            return True
        if (
            page.get_by_role("button", name="是").count() > 0
            and page.get_by_role("button", name="否").count() > 0
            and ("登录" in body or "signed" in body.lower())
        ):
            return True
    except Exception:
        pass
    return False


def _click_i_next(page):
    for sel in (NEXT_SELECTOR, 'input#iNext', 'input[type="submit"][value="下一步"]'):
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=5000)
                return True
        except Exception:
            continue
    try:
        page.get_by_role("button", name="下一步").first.click(timeout=5000)
        return True
    except Exception:
        return False


def _click_send_code(page):
    """点击「发送验证码」data-testid=primaryButton。"""
    try:
        btn = page.get_by_test_id("primaryButton")
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=8000)
            return True
    except Exception:
        pass
    for text in ("发送验证码", "Send code", "Send verification code"):
        try:
            loc = page.get_by_role("button", name=text)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=8000)
                return True
        except Exception:
            pass
    return False


def _fill_proof_email(page, address):
    """填入完整辅助邮箱到 proof-confirmation-email-input。"""
    for sel in (PROOF_EMAIL_INPUT, 'input[type="email"]', 'input[name*="proof"]', 'input[placeholder*="电子"]'):
        try:
            loc = page.locator(sel)
            if loc.count() <= 0:
                continue
            box = loc.first
            if not box.is_visible():
                continue
            box.click(timeout=3000)
            box.fill("")
            box.fill(address, timeout=8000)
            return True
        except Exception:
            continue
    return False


def _fill_code_entry_digits(page, code):
    """6 格 #codeEntry-0..5 逐位输入（一字一格）；满 6 位自动验证。"""
    code = "".join(c for c in str(code) if c.isdigit())[:CODE_ENTRY_COUNT]
    if len(code) < 4:
        return False

    def _set_one(box, ch):
        box.click(timeout=3000)
        page.wait_for_timeout(80)
        try:
            box.fill("")
        except Exception:
            pass
        # Prefer slow type so React/Fluent advances focus
        try:
            box.type(ch, delay=120, timeout=3000)
        except Exception:
            box.fill(ch, timeout=3000)
        try:
            box.evaluate(
                """(el, v) => {
                    const proto = window.HTMLInputElement && window.HTMLInputElement.prototype;
                    const desc = proto && Object.getOwnPropertyDescriptor(proto, 'value');
                    if (desc && desc.set) { desc.set.call(el, v); }
                    else { el.value = v; }
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    el.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: v }));
                }""",
                ch,
            )
        except Exception:
            pass
        page.wait_for_timeout(150)

    # Path A: explicit 6 boxes
    try:
        first = page.locator(f"#{CODE_ENTRY_PREFIX}0").first
        first.wait_for(state="visible", timeout=8000)
        for i, ch in enumerate(code):
            box = page.locator(f"#{CODE_ENTRY_PREFIX}{i}").first
            box.wait_for(state="visible", timeout=5000)
            _set_one(box, ch)
        page.wait_for_timeout(1500)
        return True
    except Exception:
        pass

    # Path B: generic otp / digit inputs
    try:
        digs = page.locator(
            'input[autocomplete="one-time-code"], '
            'input[inputmode="numeric"], '
            'input[maxlength="1"]'
        )
        n = digs.count()
        if n >= 4:
            for i, ch in enumerate(code[: min(n, CODE_ENTRY_COUNT)]):
                box = digs.nth(i)
                if not box.is_visible():
                    continue
                _set_one(box, ch)
            page.wait_for_timeout(1500)
            return True
    except Exception:
        pass

    # Path C: type full code into first box (auto-advance UIs)
    try:
        first = page.locator(f"#{CODE_ENTRY_PREFIX}0").first
        first.click(timeout=2000)
        try:
            first.fill("")
        except Exception:
            pass
        first.type(code, delay=150, timeout=15000)
        page.wait_for_timeout(1500)
        return True
    except Exception:
        return False


def _click_kmsi_no(page, log=None):
    """保持登录状态？→ 点「否」data-testid=secondaryButton。"""
    def _log(msg, level="INFO"):
        if log:
            log("kmsi", msg, level)

    try:
        btn = page.get_by_test_id("secondaryButton")
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=5000)
            _log("已点击 secondaryButton 否", "OK")
            page.wait_for_timeout(1000)
            return True
    except Exception:
        pass
    for text in ("否", "No"):
        try:
            loc = page.get_by_role("button", name=text)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=5000)
                _log(f"已点击按钮 {text}", "OK")
                page.wait_for_timeout(1000)
                return True
        except Exception:
            pass
    try:
        loc = page.locator(KMSI_NO_BTN)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click(timeout=5000)
            _log("已点击 KMSI_NO_BTN", "OK")
            page.wait_for_timeout(1000)
            return True
    except Exception:
        pass
    return False


def _skip_protect(page, log):
    """Best-effort leave protect / add-email interrupt page."""
    # classic skip link
    try:
        skip = page.locator("#iShowSkip")
        if skip.count() > 0 and skip.first.is_visible():
            skip.first.click(timeout=4000)
            if log:
                log("recovery", "绑定失败后回退：已点 #iShowSkip 暂时跳过", "WARN")
            page.wait_for_timeout(800)
            return True
    except Exception:
        pass
    # text-based skip / later / not now
    for text in ("暂时跳过", "跳过", "稍后", "以后再说", "Skip for now", "Skip", "Not now", "Later"):
        try:
            loc = page.get_by_role("button", name=text)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=4000)
                if log:
                    log("recovery", f"绑定失败后回退：已点按钮 {text}", "WARN")
                page.wait_for_timeout(800)
                return True
        except Exception:
            pass
        try:
            loc = page.get_by_text(text, exact=False)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=4000)
                if log:
                    log("recovery", f"绑定失败后回退：已点文案 {text}", "WARN")
                page.wait_for_timeout(800)
                return True
        except Exception:
            pass
    # secondary / cancel style buttons
    try:
        btn = page.get_by_test_id("secondaryButton")
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=4000)
            if log:
                log("recovery", "绑定失败后回退：已点 secondaryButton", "WARN")
            page.wait_for_timeout(800)
            return True
    except Exception:
        pass
    return False



def _find_backup_email_box(page, timeout_ms=8000):
    """Locate the recovery-email input across old and new Microsoft UIs.

    Newer interrupt/credentialaction pages often render the input only after
    the "Add email address" CTA is clicked, sometimes with a short delay or
    different attributes. Poll for up to timeout_ms.
    """
    selectors = (
        BACKUP_EMAIL_SELECTOR,                 # #EmailAddress (old)
        'input[type="email"]',
        'input[name="EmailAddress"]',
        'input[name="email"]',
        'input[name="Email"]',
        'input[autocomplete="email"]',
        'input[placeholder*="电子"]',
        'input[placeholder*="email" i]',
        'input[placeholder*="Email" i]',
        'input[aria-label*="电子"]',
        'input[aria-label*="Email" i]',
        'input[data-testid*="email" i]',
        'input[id*="Email" i]',
        'input[id*="email" i]',
        # newer interrupt / Fluent variants
        'input[type="text"][name*="mail" i]',
        'input[type="text"][id*="mail" i]',
        'input[type="text"][placeholder*="@" i]',
    )
    deadline = time.time() + max(timeout_ms, 500) / 1000.0
    while time.time() < deadline:
        for sel in selectors:
            try:
                loc = page.locator(sel)
                if loc.count() <= 0:
                    continue
                box = loc.first
                if box.is_visible():
                    return box
            except Exception:
                continue
        # last resort: first visible text-like input that is not password/hidden
        try:
            for loc in page.locator("input").all():
                try:
                    t = (loc.get_attribute("type") or "text").lower()
                    if t in ("password", "hidden", "checkbox", "radio", "submit", "button"):
                        continue
                    # skip tiny or off-screen inputs
                    try:
                        box = loc.bounding_box()
                        if not box or box.get("width", 0) < 40:
                            continue
                    except Exception:
                        pass
                    if loc.is_visible():
                        return loc
                except Exception:
                    continue
        except Exception:
            pass
        page.wait_for_timeout(250)
    return None


def _click_next_any(page):
    """Click Next / Add on classic #iNext or Fluent primaryButton."""
    if _click_i_next(page):
        return True
    try:
        btn = page.get_by_test_id("primaryButton")
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=5000)
            return True
    except Exception:
        pass
    for name in (
        "下一步", "Next", "继续", "Continue",
        "添加", "Add", "添加电子邮件", "Add email",
        "添加电子邮件地址", "Add email address",
    ):
        try:
            loc = page.get_by_role("button", name=name)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=5000)
                return True
        except Exception:
            pass
        try:
            loc = page.get_by_text(name, exact=False)
            if loc.count() > 0 and loc.first.is_visible():
                # avoid privacy/footer links
                tag = ""
                try:
                    tag = (loc.first.evaluate("el => el.tagName") or "").lower()
                except Exception:
                    pass
                if tag in ("a", "span", "div", "button", "input"):
                    loc.first.click(timeout=5000)
                    return True
        except Exception:
            pass
    try:
        loc = page.locator('input[type="submit"]')
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click(timeout=5000)
            return True
    except Exception:
        pass
    return False


def _click_add_email_cta(page, log=None):
    """Click the real 'Add email' CTA and verify an email input appears.

    Prefer role=button / primaryButton / JS click. Bare get_by_text often
    hits non-interactive labels and never opens the form (user has to click).
    Returns True only if an email input becomes visible after the click.
    """
    def _log(msg, level="INFO"):
        if log:
            log("recovery", msg, level)

    def _input_visible():
        box = _find_backup_email_box(page, timeout_ms=1200)
        return box is not None

    if _input_visible():
        return True

    candidates = []

    # 1) role=button with known labels (most reliable)
    for name in (
        "添加电子邮件地址",
        "添加电子邮件",
        "Add email address",
        "Add an email",
        "Add email",
        "添加",
        "Add",
    ):
        try:
            btn = page.get_by_role("button", name=name)
            if btn.count() > 0:
                candidates.append(("role:" + name, btn.first))
        except Exception:
            pass

    # 2) Fluent primaryButton
    try:
        btn = page.get_by_test_id("primaryButton")
        if btn.count() > 0:
            candidates.append(("primaryButton", btn.first))
    except Exception:
        pass

    # 3) common submit / next style
    for sel in (
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("添加电子邮件")',
        'button:has-text("Add email")',
        'a:has-text("添加电子邮件")',
        'a:has-text("Add email")',
    ):
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                candidates.append((sel, loc.first))
        except Exception:
            pass

    # 4) text node → climb to nearest button/a/div[role=button]
    for name in ("添加电子邮件地址", "添加电子邮件", "Add email address", "Add an email"):
        try:
            loc = page.get_by_text(name, exact=False)
            n = min(loc.count(), 4)
            for i in range(n):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                except Exception:
                    continue
                candidates.append((f"text:{name}#{i}", el))
        except Exception:
            pass

    seen = set()
    for label, loc in candidates:
        key = label
        if key in seen:
            continue
        seen.add(key)
        try:
            try:
                loc.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
            # normal click
            try:
                loc.click(timeout=4000)
            except Exception:
                try:
                    loc.click(timeout=3000, force=True)
                except Exception:
                    # JS click fallback
                    try:
                        loc.evaluate("el => el.click()")
                    except Exception:
                        continue
            _log(f"已尝试点击 CTA ({label})", "INFO")
            page.wait_for_timeout(1500)
            if _input_visible():
                _log(f"CTA 点击成功，邮箱输入框已出现 ({label})", "OK")
                return True
        except Exception as exc:
            _log(f"CTA 点击失败 ({label}): {exc}", "WARN")
            continue

    # Last resort: JS scan for visible button-like nodes containing add-email text
    try:
        clicked = page.evaluate(
            """() => {
                const texts = ['添加电子邮件地址', '添加电子邮件', 'Add email address', 'Add an email', 'Add email'];
                const nodes = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="submit"], div[tabindex]'));
                for (const el of nodes) {
                    const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
                    if (!t) continue;
                    for (const needle of texts) {
                        if (t.includes(needle)) {
                            const r = el.getBoundingClientRect();
                            if (r.width < 8 || r.height < 8) continue;
                            el.click();
                            return t.slice(0, 40);
                        }
                    }
                }
                return null;
            }"""
        )
        if clicked:
            _log(f"已 JS 点击 CTA: {clicked}", "INFO")
            page.wait_for_timeout(1800)
            if _input_visible():
                _log("JS CTA 点击成功，邮箱输入框已出现", "OK")
                return True
    except Exception as exc:
        _log(f"JS CTA 扫描失败: {exc}", "WARN")

    return _input_visible()

def bind_recovery_email(page, temp_mail_cfg, log=None, code_timeout=120):
    """在保护帐户页绑定备用邮箱并输入验证码。

    成功返回 (True, session_dict)，session 含 address/jwt 供 OAuth 冷登录复用。
    失败返回 (False, None)。
    """
    def _log(stage, msg, level="INFO"):
        if log:
            log(stage, msg, level)

    if not is_protect_account_page(page) and not is_ott_code_page(page):
        return False, None

    if is_ott_code_page(page) and not is_protect_account_page(page):
        try:
            if page.locator(BACKUP_EMAIL_SELECTOR).count() == 0:
                _log("recovery", "仅代码页且无邮箱框，跳过二次绑定", "WARN")
                return True, None
        except Exception:
            pass
        _log("recovery", "已在代码页但无法新建接码会话", "FAIL")
        return False, None

    client = client_from_config(temp_mail_cfg or {})
    try:
        addr, token = client.create_address()
    except Exception as exc:
        _log("recovery", f"创建临时邮箱失败: {exc}", "FAIL")
        _skip_protect(page, log)
        return False, None

    session = {
        "address": addr,
        "token": token,
        "jwt": token,  # keep jwt key for backward compatibility
    }
    _log("recovery", f"smvmail 临时邮箱已创建 addr={addr}", "OK")
    after_ts = time.time()

    try:
        # Some flows show only a CTA first (添加电子邮件) — must open the form
        email_box = _find_backup_email_box(page, timeout_ms=2000)
        if email_box is None:
            clicked = _click_add_email_cta(page, log=log)
            if not clicked:
                # one more full attempt after short settle
                page.wait_for_timeout(1500)
                clicked = _click_add_email_cta(page, log=log)
            email_box = _find_backup_email_box(page, timeout_ms=8000)
        if email_box is None:
            page.wait_for_timeout(2000)
            email_box = _find_backup_email_box(page, timeout_ms=5000)
        if email_box is None:
            raise RuntimeError("找不到备用邮箱输入框（CTA 未真正打开表单 / 旧#EmailAddress / 新credentialaction）")
        email_box.wait_for(state="visible", timeout=10000)
        email_box.click(timeout=3000)
        try:
            email_box.fill("")
        except Exception:
            pass
        # type slowly so React/Fluent registers the value
        try:
            email_box.type(addr, delay=40, timeout=15000)
        except Exception:
            email_box.fill(addr, timeout=5000)
        page.wait_for_timeout(500)
        if not _click_next_any(page):
            # one more try after short wait
            page.wait_for_timeout(800)
            if not _click_next_any(page):
                raise RuntimeError("无法点击下一步/添加 提交备用邮箱")
        _log("recovery", f"已提交备用邮箱 {addr}", "INFO")
    except Exception as exp:
        _log("recovery", f"填写备用邮箱失败: {exp}", "FAIL")
        _skip_protect(page, log)
        return False, None

    # Wait for either single-box #iOttText or 6-box #codeEntry-0
    code_ui = None
    for _ in range(40):
        if is_ott_code_page(page):
            code_ui = "ott"
            break
        if is_code_entry_page(page):
            code_ui = "six"
            break
        try:
            if page.locator(f"#{CODE_ENTRY_PREFIX}0").count() > 0:
                code_ui = "six"
                break
        except Exception:
            pass
        page.wait_for_timeout(500)

    if code_ui is None:
        if is_protect_account_page(page):
            _log("recovery", "提交后仍在保护帐户页（未出现验证码框）", "WARN")
            _skip_protect(page, log)
            return False, None
        _log("recovery", "未出现验证码输入框，视为可能已完成", "WARN")
        return True, session

    page.wait_for_timeout(1500)
    code = client.wait_for_code(
        timeout_sec=int((temp_mail_cfg or {}).get("code_timeout", code_timeout)),
        poll_sec=float((temp_mail_cfg or {}).get("poll_interval", 3)),
        after_ts=after_ts - 5,
        log=log,
    )
    if not code:
        _log("recovery", "未收到微软验证码，尝试暂时跳过", "FAIL")
        try:
            page.go_back(timeout=5000)
            page.wait_for_timeout(1000)
            _skip_protect(page, log)
        except Exception:
            pass
        return False, None

    code_digits = "".join(c for c in str(code) if c.isdigit())
    _log("recovery", f"准备填入验证码 code={code_digits} ui={code_ui}", "INFO")

    try:
        if code_ui == "six" or is_code_entry_page(page):
            if not _fill_code_entry_digits(page, code_digits):
                raise RuntimeError("6格验证码逐位填写失败")
            _log("recovery", f"已逐位填入 6 格验证码 code={code_digits}", "OK")
            page.wait_for_timeout(1500)
            return True, session

        # single box #iOttText — type digit-by-digit
        ott = page.locator(VERIFY_CODE_SELECTOR).first
        ott.wait_for(state="visible", timeout=10000)
        ott.click(timeout=3000)
        try:
            ott.fill("")
        except Exception:
            pass
        ott.type(code_digits, delay=120, timeout=12000)
        page.wait_for_timeout(400)
        if not _click_next_any(page):
            try:
                page.keyboard.press("Enter")
            except Exception:
                pass
        _log("recovery", f"已逐位提交单框验证码 code={code_digits}", "OK")
        page.wait_for_timeout(1500)
        return True, session
    except Exception as exc:
        _log("recovery", f"提交验证码失败: {exc}", "FAIL")
        return False, None


def _client_from_session(session, temp_mail_cfg):
    """Rebuild client from saved session so we can receive codes for the same address."""
    token = (session or {}).get("token") or (session or {}).get("jwt")
    if not session or not token:
        return None
    client = client_from_config(temp_mail_cfg or {})
    client.address = session.get("address")
    client.token = token
    return client


def verify_bound_email_on_login(page, bound_session, temp_mail_cfg, log=None, code_timeout=180):
    """OAuth 冷登录验证已绑定辅助邮箱全流程。

    bound_session: {address, jwt, ...} 注册绑定阶段保存。
    步骤：
      1) 填 #proof-confirmation-email-input + 点「发送验证码」
      2) 轮询临时邮箱取码 → 填 #codeEntry-0..5（无提交按钮，自动验证）
      3) 若出现「保持登录」→ 点 secondaryButton「否」
    """
    def _log(stage, msg, level="INFO"):
        if log:
            log(stage, msg, level)

    # 仅「保持登录」页：点否即可
    if is_kmsi_page(page) and not is_proof_confirm_page(page) and not is_code_entry_page(page):
        ok = _click_kmsi_no(page, log=log)
        if ok:
            _log("proof_verify", "仅 KMSI 页，已点「否」", "OK")
        return ok

    if not bound_session or not bound_session.get("address"):
        _log("proof_verify", "无已绑定辅助邮箱会话，无法验证", "FAIL")
        return False

    bound_address = bound_session["address"]
    client = _client_from_session(bound_session, temp_mail_cfg)
    if client is None:
        _log("proof_verify", "缺少绑定阶段 token，无法接码", "FAIL")
        return False

    # --- 发码页 ---
    if is_proof_confirm_page(page):
        if not _fill_proof_email(page, bound_address):
            _log("proof_verify", f"无法填写辅助邮箱框 addr={bound_address}", "FAIL")
            return False
        _log("proof_verify", f"已填写辅助邮箱 {bound_address}", "INFO")
        page.wait_for_timeout(300)
        after_ts = time.time()
        if not _click_send_code(page):
            _log("proof_verify", "无法点击「发送验证码」", "FAIL")
            return False
        _log("proof_verify", "已点击发送验证码", "OK")
    elif is_code_entry_page(page) or is_ott_code_page(page):
        after_ts = time.time() - 30
        _log("proof_verify", "已在代码页，直接接码", "INFO")
    else:
        return False

    # 等 6 格或旧单框
    code_ready = False
    for _ in range(40):
        if is_code_entry_page(page) or is_ott_code_page(page):
            code_ready = True
            break
        # 「已收到代码」入口
        try:
            for text in ("已收到代码", "I have a code", "I already have a code"):
                loc = page.get_by_text(text, exact=False)
                if loc.count() > 0 and loc.first.is_visible():
                    loc.first.click(timeout=4000)
                    page.wait_for_timeout(800)
                    break
        except Exception:
            pass
        page.wait_for_timeout(500)

    if not code_ready:
        _log("proof_verify", "未出现验证码输入页", "FAIL")
        return False

    page.wait_for_timeout(1500)
    code = client.wait_for_code(
        timeout_sec=int((temp_mail_cfg or {}).get("code_timeout", code_timeout)),
        poll_sec=float((temp_mail_cfg or {}).get("poll_interval", 3)),
        after_ts=after_ts - 5,
        log=log,
    )
    if not code:
        _log("proof_verify", "未收到验证码", "FAIL")
        return False

    # 填码
    if is_code_entry_page(page):
        if not _fill_code_entry_digits(page, code):
            _log("proof_verify", f"6 格填码失败 code={code}", "FAIL")
            return False
        _log("proof_verify", f"已填入 6 格验证码 code={code}（自动提交）", "OK")
    else:
        try:
            ott = page.locator(VERIFY_CODE_SELECTOR).first
            ott.click(timeout=3000)
            ott.fill("")
            ott.fill(code, timeout=5000)
            if not _click_i_next(page):
                page.keyboard.press("Enter")
            _log("proof_verify", f"已提交单框验证码 code={code}", "OK")
        except Exception as exc:
            _log("proof_verify", f"单框填码失败: {exc}", "FAIL")
            return False

    # 等跳转 / KMSI
    page.wait_for_timeout(2000)
    for _ in range(15):
        if is_kmsi_page(page):
            if _click_kmsi_no(page, log=log):
                _log("proof_verify", "已点保持登录「否」", "OK")
            break
        # 已到 consent / 其它页
        try:
            if page.locator('[data-testid="appConsentPrimaryButton"]').count() > 0:
                break
            if "localhost" in (page.url or "") and "code=" in (page.url or ""):
                break
        except Exception:
            pass
        page.wait_for_timeout(400)

    # 再扫一次 KMSI（有时慢）
    if is_kmsi_page(page):
        _click_kmsi_no(page, log=log)

    return True