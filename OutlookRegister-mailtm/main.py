import os
import time
import json
import atexit
import signal
import threading
from controllers.oauth2 import (
    get_oauth2_token, CLIENT_ID, _extract_code_from_url,
    build_auth_url, _wait_for_auth_entry_state,
    _perform_login_after_cookie_fail, _click_consent_and_exchange, _exchange_captured_code,
    _settle_auth_page, _disable_auth_page_autofill, AUTH_NAV_TIMEOUT_MS, AUTH_ENTRY_TIMEOUT_MS,
    _resolve_account_type, _dump_auth_page,
)
from concurrent.futures import ThreadPoolExecutor
from utils import generate_account_identity, generate_strong_password
from controllers.outlook_controller import OutlookController

RESULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'Results')
RESULT_WRITE_LOCK = threading.Lock()
DEFAULT_BROWSER_PROFILES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'browser_profiles')
_RUNTIME = {
    'controller': None,
    'profiles_root': DEFAULT_BROWSER_PROFILES,
    'cleaned': False,
    'interrupt_requested': False,
}

BATCH_TIMEOUT_SECONDS = 300  # 5 minutes

FAILED_OAUTH2_FILE = os.path.join(RESULTS_DIR, 'failed_oauth2.txt')
RECOVERED_FILE     = os.path.join(RESULTS_DIR, 'recovered_oauth2.txt')
STILL_FAILED_FILE  = os.path.join(RESULTS_DIR, 'still_failed_oauth2.txt')


def _cleanup_browser_profiles_on_exit(force_dir_wipe=True):
    ctrl = _RUNTIME.get('controller')
    if not _RUNTIME.get('cleaned'):
        _RUNTIME['cleaned'] = True
        try:
            if ctrl is not None:
                ctrl.clean_up(type='all_browser')
        except Exception:
            pass
    if force_dir_wipe:
        root = _RUNTIME.get('profiles_root') or DEFAULT_BROWSER_PROFILES
        if ctrl is not None and getattr(ctrl, 'browser_user_data_root', None):
            root = ctrl.browser_user_data_root
        try:
            OutlookController.clear_browser_profiles_dir(root, log_fn=None)
        except Exception:
            pass


def _request_interrupt(signum=None, frame=None):
    _RUNTIME['interrupt_requested'] = True
    raise KeyboardInterrupt()


def interrupt_requested():
    return bool(_RUNTIME.get('interrupt_requested'))


def _resolve_recovery_email(page=None, controller=None, recovery_session=None):
    """Prefer recovery bound during OAuth, then registration session, then controller status."""
    # 1) OAuth-phase bind (stored on page by oauth2._handle_protect_account)
    if page is not None:
        try:
            sess = getattr(page, '_oauth_recovery_session', None)
            if isinstance(sess, dict) and sess.get('address'):
                return sess.get('address') or ""
        except Exception:
            pass
    # 2) Explicit session passed from registration
    if recovery_session and isinstance(recovery_session, dict) and recovery_session.get('address'):
        return recovery_session.get('address') or ""
    # 3) Controller thread-local status
    if controller is not None:
        try:
            sess = (controller.recovery_bind_status().get('session') or {})
            if sess.get('address'):
                return sess.get('address') or ""
        except Exception:
            pass
    return ""


def append_oauth_result(email, password, recovery_email=None, refresh_token=None):
    """Save account: email|password|recovery"""
    os.makedirs(RESULTS_DIR, exist_ok=True)
    recovery = recovery_email or ""
    line = f"{email}|{password}|{recovery}"
    with RESULT_WRITE_LOCK:
        with open(os.path.join(RESULTS_DIR, 'accounts.txt'), 'a', encoding='utf-8') as f:
            f.write(line + "\n")
        if refresh_token:
            with open(os.path.join(RESULTS_DIR, 'oauth2.txt'), 'a', encoding='utf-8') as f:
                # CHANGED: pipe-delimited, token before client_id
                f.write(f"{email}|{password}|{refresh_token}|{CLIENT_ID}\n")


def append_failed_oauth_result(email, password, recovery_email=None, reason='oauth2_failed'):
    """Write accounts that were created but failed token exchange."""
    os.makedirs(RESULTS_DIR, exist_ok=True)
    recovery = recovery_email or ""
    line = f"{email}|{password}|{recovery}|{reason}"
    with RESULT_WRITE_LOCK:
        with open(FAILED_OAUTH2_FILE, 'a', encoding='utf-8') as f:
            f.write(line + "\n")


def load_failed_accounts():
    """Read failed_oauth2.txt → list of (email, password, recovery, reason)."""
    if not os.path.isfile(FAILED_OAUTH2_FILE):
        return []
    entries = []
    with open(FAILED_OAUTH2_FILE, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split('|')
            if len(parts) >= 2:
                email    = parts[0]
                password = parts[1]
                recovery = parts[2] if len(parts) > 2 else ''
                reason   = parts[3] if len(parts) > 3 else 'oauth2_failed'
                entries.append((email, password, recovery, reason))
    return entries


def recover_token_for_account(data, email, password, recovery_email=''):
    """
    Open a fresh browser, log in with email+password, retrieve OAuth2 token.
    Returns (True, refresh_token) or (False, None).
    """
    from controllers.outlook_controller import OutlookController
    controller = OutlookController(data)
    page = None
    try:
        page = controller.get_thread_page()
        if not page:
            return False, None
        temp_mail_cfg = None
        if recovery_email:
            temp_mail_cfg = {'address': recovery_email}
        ok, refresh_token = _login_and_get_token(
            page,
            email.split('@')[0],
            password,
            prefix=f"[RECOVER:{email}]",
            temp_mail_cfg=temp_mail_cfg,
        )
        return ok, refresh_token
    except Exception as e:
        print(f"[RECOVER] Exception for {email}: {e}")
        return False, None
    finally:
        try:
            controller.clean_up(type='all_browser')
        except Exception:
            pass


def run_token_recovery_pass(data, controller):
    """
    After main batch: read failed_oauth2.txt, open fresh browser per account,
    attempt to retrieve token. Writes recovered to recovered_oauth2.txt,
    permanent failures to still_failed_oauth2.txt.
    """
    entries = load_failed_accounts()
    if not entries:
        controller.log_plain("[Recovery] No failed accounts to recover.")
        return

    controller.log_plain(
        f"[Recovery] Starting token recovery pass for {len(entries)} account(s)..."
    )
    os.makedirs(RESULTS_DIR, exist_ok=True)

    recovered  = 0
    still_fail = 0

    for email, password, recovery_email, reason in entries:
        if interrupt_requested():
            controller.log_plain("[Recovery] Interrupted — stopping recovery pass.")
            break

        controller.log_plain(f"[Recovery] Attempting: {email}")
        ok, refresh_token = recover_token_for_account(data, email, password, recovery_email)

        if ok and refresh_token:
            controller.log_plain(f"[Recovery] SUCCESS: {email}")
            append_oauth_result(email, password,
                                recovery_email=recovery_email,
                                refresh_token=refresh_token)
            with RESULT_WRITE_LOCK:
                with open(RECOVERED_FILE, 'a', encoding='utf-8') as f:
                    f.write(f"{email}|{password}|{recovery_email}|{refresh_token}\n")
            recovered += 1
        else:
            controller.log_plain(f"[Recovery] FAILED again: {email}")
            with RESULT_WRITE_LOCK:
                with open(STILL_FAILED_FILE, 'a', encoding='utf-8') as f:
                    f.write(f"{email}|{password}|{recovery_email}|permanent_fail\n")
            still_fail += 1

    controller.log_plain(
        f"[Recovery] Done — recovered={recovered} still_failed={still_fail}"
    )
    try:
        os.remove(FAILED_OAUTH2_FILE)
    except Exception:
        pass


def run_batch_with_timeout(controller, concurrent_flows, tasks, success_tasks,
                            task_offset, progress_total, progress_base_succeeded,
                            progress_base_failed, run_started_at):
    """Run the batch with a hard 5-minute wall clock. Saves partials on timeout."""
    result = [0, 0]
    exc_holder = [None]

    def _run():
        try:
            result[0], result[1] = run_concurrent_flows(
                controller,
                concurrent_flows,
                tasks=tasks,
                success_tasks=success_tasks,
                task_offset=task_offset,
                progress_total=progress_total,
                progress_base_succeeded=progress_base_succeeded,
                progress_base_failed=progress_base_failed,
                run_started_at=run_started_at,
            )
        except KeyboardInterrupt:
            _RUNTIME['interrupt_requested'] = True
        except Exception as e:
            exc_holder[0] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=BATCH_TIMEOUT_SECONDS)

    if t.is_alive():
        controller.log_plain(
            f"[Timeout] Batch exceeded {BATCH_TIMEOUT_SECONDS}s — cancelling. "
            f"Saving {result[0]} succeeded so far."
        )
        _RUNTIME['interrupt_requested'] = True
        t.join(timeout=8)
        return result[0], result[1], True  # timed_out=True

    if exc_holder[0]:
        raise exc_holder[0]

    return result[0], result[1], False  # timed_out=False


def _login_and_get_token(page, email, password, prefix='', failure_hook=None, log_hook=None, current_proxy='', token_proxy_getter=None, temp_mail_cfg=None, recovery_already_bound=False, recovery_session=None):
    from controllers.oauth2 import _handle_protect_account, _handle_proof_verify, _handle_kmsi
    auth_url = build_auth_url(prefer_sso=True)
    captured_code = [None]

    def _log(stage, message, level='INFO'):
        if log_hook:
            log_hook(stage, message, level)
            return
        tag = prefix if prefix else "[OAuth2:NEW]"
        print(f"{tag}[{level}] {time.strftime('%H:%M:%S')} | {stage} | {message}")

    def on_request(request):
        code = _extract_code_from_url(request.url)
        if code:
            captured_code[0] = code

    def on_frame_navigated(frame):
        code = _extract_code_from_url(frame.url)
        if code:
            captured_code[0] = code

    page.on('request', on_request)
    page.on('framenavigated', on_frame_navigated)

    try:
        _log('start', '开始 OAuth2 (新浏览器+新IP)')
        page.goto(auth_url, timeout=AUTH_NAV_TIMEOUT_MS, wait_until="domcontentloaded")
        _settle_auth_page(page, _log, 'goto')
        _disable_auth_page_autofill(page, _log)
        _log('goto', '进入auth页面')

        state = _wait_for_auth_entry_state(page, timeout_ms=AUTH_ENTRY_TIMEOUT_MS)
        _log('entry', f'首次检测状态={state}')

        if state == 'account_type':
            state = _resolve_account_type(page, _log, captured_code=captured_code)
            _log('entry', f'帐户类型处理后状态={state}')
        if state == 'protect_account':
            state = _handle_protect_account(
                page, _log, temp_mail_cfg=temp_mail_cfg, failure_hook=failure_hook,
                already_bound=recovery_already_bound,
            )
            _log('entry', f'保护帐户处理后状态={state}')
        if state == 'proof_verify':
            state = _handle_proof_verify(
                page, _log, temp_mail_cfg=temp_mail_cfg,
                recovery_session=recovery_session, failure_hook=failure_hook,
            )
            _log('entry', f'proof 验证后状态={state}')
        if state == 'kmsi':
            state = _handle_kmsi(page, _log)
            _log('entry', f'kmsi 处理后状态={state}')

        if state in ('login_email', 'login_password', 'account_type', 'protect_account', 'proof_verify', 'kmsi'):
            _log('entry', '新浏览器路径禁止 cookie recovery，直接进入登录流程', 'INFO')
            ok = _perform_login_after_cookie_fail(
                page,
                email,
                password,
                _log,
                failure_hook=failure_hook,
                state=state,
                captured_code=captured_code,
                temp_mail_cfg=temp_mail_cfg,
                recovery_already_bound=recovery_already_bound,
                recovery_session=recovery_session,
            )
            if not ok:
                return False, None
            if captured_code[0]:
                ok, refresh_token = _exchange_captured_code(
                    page,
                    captured_code,
                    _log,
                    failure_hook=failure_hook,
                    current_proxy=current_proxy,
                    token_proxy_getter=token_proxy_getter,
                )
                if not ok:
                    return False, None
                _log('token', 'token获取成功!', 'OK')
                return True, refresh_token
            state = _wait_for_auth_entry_state(page, timeout_ms=8000)
            if state == 'account_type':
                state = _resolve_account_type(page, _log, captured_code=captured_code)
            if state == 'protect_account':
                state = _handle_protect_account(
                    page, _log, temp_mail_cfg=temp_mail_cfg, failure_hook=failure_hook,
                    already_bound=recovery_already_bound,
                )
            if state == 'proof_verify':
                state = _handle_proof_verify(
                    page, _log, temp_mail_cfg=temp_mail_cfg,
                    recovery_session=recovery_session, failure_hook=failure_hook,
                )
            if state == 'kmsi':
                state = _handle_kmsi(page, _log)
            _log('entry', f'登录后阶段={state}')

        if state == 'code' and captured_code[0]:
            ok, refresh_token = _exchange_captured_code(
                page,
                captured_code,
                _log,
                failure_hook=failure_hook,
                current_proxy=current_proxy,
                token_proxy_getter=token_proxy_getter,
            )
            if not ok:
                return False, None
            _log('token', 'token获取成功!', 'OK')
            return True, refresh_token

        if state == 'consent':
            ok, refresh_token = _click_consent_and_exchange(
                page,
                captured_code,
                _log,
                failure_hook=failure_hook,
                current_proxy=current_proxy,
                token_proxy_getter=token_proxy_getter,
            )
            if not ok:
                return False, None
            _log('token', 'token获取成功!', 'OK')
            return True, refresh_token

        if failure_hook:
            failure_hook('oauth_consent_fail')
        _dump_auth_page(page, _log)
        _log('entry', f'未进入同意或登录页面，最终状态={state}', 'FAIL')
        return False, None

    except Exception as e:
        _log('exception', f'异常: {e}', 'FAIL')
        return False, None

    finally:
        page.remove_listener('request', on_request)
        page.remove_listener('framenavigated', on_frame_navigated)


def process_single_flow(controller, task_num=0, total=0):
    page = None
    t_start = time.time()
    task_ok = False
    progress_noted = False

    def _note(ok):
        nonlocal progress_noted
        if progress_noted:
            return
        progress_noted = True
        try:
            controller.note_task_finished(ok, total)
        except Exception:
            pass

    try:
        controller.set_task_prefix(task_num, total)
        page = controller.get_thread_page()
        if not page:
            controller.log_event('REGISTER', 'FAIL', 'bootstrap', "浏览器页面创建失败，跳过当前任务")
            _note(False)
            return False
        current_proxy = getattr(controller.thread_local, '_proxy', '')
        email, first_name, last_name = generate_account_identity()
        password = generate_strong_password()
        controller.log_event(
            'REGISTER', 'INFO', 'account',
            f"Generate {email}{controller.email_suffix} name={first_name} {last_name}",
        )

        result = controller.outlook_register(
            page, email, password, first_name=first_name, last_name=last_name,
        )
        email = getattr(controller.thread_local, 'account_local', None) or email

        if result == 'handed_off':
            controller.log_event(
                'REGISTER', 'OK', 'finish',
                f"策略2交接完成(验证码起由人工) ({time.time()-t_start:.0f}s)",
            )
            task_ok = True
            _note(True)
            return True

        if result and not controller.enable_oauth2:
            full_email = f"{email}{controller.email_suffix}"
            recovery_addr = _resolve_recovery_email(page=page, controller=controller)
            append_oauth_result(full_email, password, recovery_email=recovery_addr)
            controller.log_event('REGISTER', 'OK', 'finish', f"成功 ({time.time()-t_start:.0f}s)")
            task_ok = True
            _note(True)
            return True

        if not result:
            controller.log_event('REGISTER', 'FAIL', 'finish', f"注册失败 ({time.time()-t_start:.0f}s)")
            _note(False)
            return False

        full_email = f"{email}{controller.email_suffix}"
        controller.log_event('OAUTH_COOKIE', 'INFO', 'start', f"注册完成，开始OAuth2: {full_email}", attempt=1)
        rec_status = controller.recovery_bind_status()
        recovery_session = rec_status.get('session')
        controller.log_event(
            'OAUTH_COOKIE', 'INFO', 'recovery_status',
            f"注册阶段 recovery_bound={rec_status['bound']} skipped={rec_status['skipped']} "
            f"session_addr={(recovery_session or {}).get('address')}",
            attempt=1,
        )
        oauth_ok, token = get_oauth2_token(
            page,
            full_email,
            password,
            RESULTS_DIR,
            failure_hook=controller.bump_failure,
            log_hook=controller.make_logger('OAUTH_COOKIE', attempt=1),
            current_proxy=current_proxy,
            token_proxy_getter=lambda exclude='': controller.fresh_proxy_url(exclude=exclude),
            temp_mail_cfg=getattr(controller, 'temp_mail_cfg', None),
            recovery_already_bound=rec_status['bound'],
            recovery_session=recovery_session,
        )

        if oauth_ok:
            recovery_addr = _resolve_recovery_email(
                page=page, controller=controller, recovery_session=recovery_session
            )
            append_oauth_result(full_email, password, recovery_email=recovery_addr, refresh_token=token)
            controller.log_event('OAUTH_COOKIE', 'OK', 'finish', f"OAuth2 token获取成功 ({time.time()-t_start:.0f}s)", attempt=1)
            task_ok = True
            _note(True)
            return True

        controller.log_event('OAUTH_COOKIE', 'WARN', 'retry_same', '同浏览器再试 OAuth 一次（沉淀 cookie 后）', attempt=1)
        try:
            page.wait_for_timeout(7000)
        except Exception:
            pass
        oauth_ok, token = get_oauth2_token(
            page,
            full_email,
            password,
            RESULTS_DIR,
            failure_hook=controller.bump_failure,
            log_hook=controller.make_logger('OAUTH_COOKIE', attempt=2),
            current_proxy=current_proxy,
            token_proxy_getter=lambda exclude='': controller.fresh_proxy_url(exclude=exclude),
            temp_mail_cfg=getattr(controller, 'temp_mail_cfg', None),
            recovery_already_bound=controller.recovery_bind_status()['bound'],
            recovery_session=controller.recovery_bind_status().get('session'),
        )
        if oauth_ok:
            recovery_addr = _resolve_recovery_email(page=page, controller=controller)
            append_oauth_result(full_email, password, recovery_email=recovery_addr, refresh_token=token)
            controller.log_event('OAUTH_COOKIE', 'OK', 'finish', f"OAuth2 token获取成功(同浏览器重试) ({time.time()-t_start:.0f}s)", attempt=2)
            task_ok = True
            _note(True)
            return True

        storage_state = None
        try:
            storage_state = page.context.storage_state()
            controller.log_event('OAUTH_NEW', 'INFO', 'cookie_export', f"已导出 storage_state cookies={len(storage_state.get('cookies') or [])}")
        except Exception as exc:
            controller.log_event('OAUTH_NEW', 'WARN', 'cookie_export', f"导出 cookie 失败: {exc}")

        controller.clean_up(page, "done_browser")
        page = None

        for attempt in range(1, 3):
            if time.time() - t_start > 600:
                controller.log_event('OAUTH_NEW', 'FAIL', 'timeout', f"任务超10分钟，放弃 ({time.time()-t_start:.0f}s)", attempt=attempt)
                controller.penalize_ip(penalty=2)
                _note(False)
                return False
            controller.set_task_prefix(task_num, total)
            controller.log_event(
                'OAUTH_NEW', 'WARN', 'retry',
                f"OAuth2 新环境重试 {attempt}/2（注入注册 cookie={bool(storage_state)}）...",
                attempt=attempt,
            )
            try:
                page = controller.get_thread_page()
                if not page:
                    controller.log_event('OAUTH_NEW', 'WARN', 'page', f"重试 {attempt} 获取页面失败，等待后重试...", attempt=attempt)
                    time.sleep(5)
                    continue
                if storage_state:
                    try:
                        page.context.add_cookies(storage_state.get('cookies') or [])
                        controller.log_event('OAUTH_NEW', 'INFO', 'cookie_import', f"已注入 cookies={len(storage_state.get('cookies') or [])}", attempt=attempt)
                    except Exception as exc:
                        controller.log_event('OAUTH_NEW', 'WARN', 'cookie_import', f"注入 cookie 失败: {exc}", attempt=attempt)
                ok, token = _login_and_get_token(
                    page,
                    full_email,
                    password,
                    prefix=controller._log_prefix_str(),
                    failure_hook=controller.bump_failure,
                    log_hook=controller.make_logger('OAUTH_NEW', attempt=attempt),
                    current_proxy=getattr(controller.thread_local, '_proxy', ''),
                    token_proxy_getter=lambda exclude='': controller.fresh_proxy_url(exclude=exclude),
                    temp_mail_cfg=getattr(controller, 'temp_mail_cfg', None),
                    recovery_already_bound=controller.recovery_bind_status()['bound'],
                    recovery_session=controller.recovery_bind_status().get('session'),
                )
                if ok:
                    recovery_addr = _resolve_recovery_email(page=page, controller=controller)
                    append_oauth_result(full_email, password, recovery_email=recovery_addr, refresh_token=token)
                    controller.log_event('OAUTH_NEW', 'OK', 'finish', f"OAuth2 token获取成功 ({time.time()-t_start:.0f}s)", attempt=attempt)
                    task_ok = True
                    _note(True)
                    return True
            except Exception as e:
                from controllers.oauth2 import _compact_exc
                controller.log_event('OAUTH_NEW', 'FAIL', 'exception', f"重试异常: {_compact_exc(e)}", attempt=attempt)
            finally:
                if page:
                    try:
                        controller.clean_up(page, "done_browser")
                    except Exception:
                        pass
                    page = None
                time.sleep(3)

        # All retries exhausted — save to failed_oauth2.txt so recovery pass can grab it
        recovery_addr = _resolve_recovery_email(controller=controller)
        append_failed_oauth_result(full_email, password, recovery_email=recovery_addr, reason='oauth_retry_exhausted')
        controller.log_event('OAUTH_NEW', 'FAIL', 'finish', f"OAuth2 同浏览器+新环境均失败，已写入failed_oauth2.txt ({time.time()-t_start:.0f}s)", attempt=2)
        controller.bump_failure('oauth_retry_exhausted')
        controller.penalize_ip(penalty=2)
        _note(False)
        return False

    except Exception as e:
        from controllers.oauth2 import _compact_exc
        controller.log_event('REGISTER', 'FAIL', 'exception', f"异常 ({time.time()-t_start:.0f}s): {_compact_exc(e)}")
        _note(False)
        return False
    finally:
        if not progress_noted:
            _note(task_ok)
        if page:
            controller.clean_up(page, "done_browser")


def build_summary_lines(controller, tasks, succeeded_tasks, failed_tasks, elapsed_total, interrupted=False):
    fs = controller.failure_stats
    total_done = succeeded_tasks + failed_tasks
    ip_fail = fs['ip_cant_open'] + fs['ip_blocked']
    captcha_reached = total_done - ip_fail
    oauth_success = succeeded_tasks
    lines = [
        "",
        "=" * 50,
        f"[Result] 状态: {'INTERRUPTED' if interrupted else 'DONE'}",
        f"[Result] 总任务目标: {tasks}",
        f"[Result] 已完成: {total_done}",
        f"[Result] 成功: {succeeded_tasks}/{max(total_done, 1)} ({succeeded_tasks / max(total_done, 1) * 100:.0f}%)",
        f"[Result] 耗时: {elapsed_total / 60:.1f}min",
        "─" * 50,
        f"[Breakdown] IP打不开页面:   {fs['ip_cant_open']:>3}个 ({fs['ip_cant_open']/max(total_done, 1)*100:5.1f}%)",
        f"[Breakdown] IP被风控拦截:   {fs['ip_blocked']:>3}个 ({fs['ip_blocked']/max(total_done, 1)*100:5.1f}%)",
        f"[Breakdown] IP失败合计:     {ip_fail:>3}个 ({ip_fail/max(total_done, 1)*100:5.1f}%)",
        f"[Breakdown] 验证码未通过:    {fs['captcha_fail']:>3}个",
        f"[Breakdown] btn2从未出现:    {fs['captcha_btn2_never_appeared']:>3}个",
        f"[Breakdown] btn2出现后失败:  {fs['captcha_btn2_appeared_but_failed']:>3}个",
        f"[Breakdown] FunCaptcha:      {fs['funcaptcha']:>3}个",
        f"[Breakdown] 注册页打开失败:  {fs['register_page_open_fail']:>3}个",
        f"[Breakdown] 注册流程失败:    {fs['register_form_fail']:>3}个",
        f"[Breakdown] 浏览器启动失败:  {fs['browser_launch_fail']:>3}个",
        f"[Breakdown] Context创建失败: {fs['browser_context_fail']:>3}个",
        f"[Breakdown] Page创建失败:    {fs['browser_page_fail']:>3}个",
        f"[Breakdown] Playwright异常:  {fs['playwright_runtime_fail']:>3}个",
        f"[Breakdown] 邮箱未初始化:    {fs['mail_init_fail']:>3}个",
        f"[Breakdown] OAuth登录超时:   {fs['oauth_login_timeout']:>3}个",
        f"[Breakdown] OAuth同意失败:   {fs['oauth_consent_fail']:>3}个",
        f"[Breakdown] OAuth密码错误:   {fs.get('oauth_password_wrong', 0):>3}个",
        f"[Breakdown] OAuth密码不可用: {fs.get('oauth_password_blocked', 0):>3}个",
        f"[Breakdown] 备用邮箱绑定失败: {fs.get('recovery_bind_fail', 0):>3}个",
        f"[Breakdown] OAuth抓码失败:   {fs['oauth_code_fail']:>3}个",
        f"[Breakdown] OAuth网络失败:   {fs['oauth_token_network_fail']:>3}个",
        f"[Breakdown] OAuth换token失败:{fs['oauth_token_fail']:>3}个",
        f"[Breakdown] OAuth重试耗尽:   {fs['oauth_retry_exhausted']:>3}个",
        "─" * 50,
    ]
    if captcha_reached > 0:
        lines.append(f"[Breakdown] 到达验证码:      {captcha_reached:>3}个")
        lines.append(f"[Breakdown] 剔除IP后成功率:   {oauth_success}/{captcha_reached} ({oauth_success/captcha_reached*100:.0f}%)")
    lines.append("=" * 50)
    return lines


def build_cumulative_lines(total_succeeded, total_failed, total_elapsed, batch_index):
    total_done = total_succeeded + total_failed
    return [
        "─" * 50,
        f"[Cumulative] 批次: {batch_index}",
        f"[Cumulative] 已完成: {total_done}",
        f"[Cumulative] 成功: {total_succeeded}/{max(total_done, 1)} ({total_succeeded / max(total_done, 1) * 100:.0f}%)",
        f"[Cumulative] 耗时: {total_elapsed / 60:.1f}min",
        "─" * 50,
    ]


def _collect_done_futures(running_futures, succeeded_tasks, failed_tasks):
    done_futures = {f for f in running_futures if f.done()}
    if not done_futures:
        return running_futures, succeeded_tasks, failed_tasks, False
    for future in done_futures:
        try:
            if future.result():
                succeeded_tasks += 1
            else:
                failed_tasks += 1
        except Exception:
            failed_tasks += 1
        running_futures.discard(future)
    return running_futures, succeeded_tasks, failed_tasks, True


def run_concurrent_flows(
    controller,
    concurrent_flows=10,
    tasks=100,
    success_tasks=None,
    task_offset=0,
    progress_total=None,
    progress_base_succeeded=0,
    progress_base_failed=0,
    run_started_at=None,
    drain_timeout_sec=600,
    stall_timeout_sec=900,
):
    task_counter = 0
    succeeded_tasks = 0
    failed_tasks = 0
    t_batch_start = time.time()
    run_started = run_started_at if run_started_at is not None else t_batch_start
    base_ok = int(progress_base_succeeded or 0)
    base_fail = int(progress_base_failed or 0)
    display_total = progress_total if progress_total is not None else tasks
    last_progress_at = t_batch_start
    if hasattr(controller, 'set_progress_base'):
        controller.set_progress_base(base_ok, base_fail, run_started)
    else:
        controller.update_runtime_stats(
            started_at=run_started,
            submitted=0,
            running=0,
            succeeded=base_ok,
            failed=base_fail,
        )

    def _sync_stats(running_n):
        controller.update_runtime_stats(
            submitted=task_counter,
            running=running_n,
            succeeded=base_ok + succeeded_tasks,
            failed=base_fail + failed_tasks,
            started_at=run_started,
        )

    def _force_abandon(running_futures, reason, timeout_sec):
        nonlocal succeeded_tasks, failed_tasks
        abandoned = len(running_futures)
        controller.log_plain(
            f"[Batch][WARN] {reason}（{timeout_sec}s），放弃 {abandoned} 个未完成 "
            f"(batch_success={succeeded_tasks}"
            f"{'/' + str(success_tasks) if success_tasks is not None else ''})"
        )
        for fut in list(running_futures):
            fut.cancel()
        try:
            controller.clean_up(type="all_browser")
        except Exception:
            pass
        t_end = time.time() + 15
        while running_futures and time.time() < t_end:
            running_futures, succeeded_tasks, failed_tasks, got = _collect_done_futures(
                running_futures, succeeded_tasks, failed_tasks
            )
            if got:
                _sync_stats(len(running_futures))
            else:
                time.sleep(0.2)
        leftover = len(running_futures)
        if leftover:
            failed_tasks += leftover
            running_futures.clear()
            controller.log_plain(
                f"[Batch][WARN] 仍有 {leftover} 个任务未返回，记为失败并继续下一批"
            )
        _sync_stats(0)
        return running_futures

    executor = ThreadPoolExecutor(max_workers=concurrent_flows)
    running_futures = set()
    stop_submit = False
    drain_started_at = None
    try:
        while True:
            running_futures, succeeded_tasks, failed_tasks, got = _collect_done_futures(
                running_futures, succeeded_tasks, failed_tasks
            )
            if got:
                last_progress_at = time.time()
                _sync_stats(len(running_futures))

            if success_tasks is not None and succeeded_tasks >= success_tasks:
                stop_submit = True
            if task_counter >= tasks:
                stop_submit = True

            if not stop_submit:
                while (
                    len(running_futures) < concurrent_flows
                    and task_counter < tasks
                    and (success_tasks is None or succeeded_tasks < success_tasks)
                ):
                    task_counter += 1
                    global_num = task_offset + task_counter
                    new_future = executor.submit(
                        process_single_flow, controller, global_num, display_total
                    )
                    running_futures.add(new_future)
                    _sync_stats(len(running_futures))
                    if display_total > 1 and global_num % max(display_total // 2, 1) == 0:
                        controller.log_plain(f"已提交 {global_num}/{display_total} 任务.")
                    last_progress_at = time.time()

            if stop_submit:
                if not running_futures:
                    break
                if drain_started_at is None:
                    drain_started_at = time.time()
                    last_progress_at = drain_started_at
                    controller.log_plain(
                        f"[Batch] 已停投递，在途收尾窗口 {drain_timeout_sec}s "
                        f"(running={len(running_futures)})"
                    )
                idle = time.time() - last_progress_at
                if idle >= drain_timeout_sec:
                    running_futures = _force_abandon(
                        running_futures, "在途收尾超时", drain_timeout_sec
                    )
                    break
            else:
                if not running_futures and task_counter >= tasks:
                    break
                if running_futures and (time.time() - last_progress_at) >= stall_timeout_sec:
                    running_futures = _force_abandon(
                        running_futures, "在途任务停滞", stall_timeout_sec
                    )
                    break

            if interrupt_requested():
                stop_submit = True
                controller.log_plain(
                    "[Signal][WARN] run_concurrent_flows 检测到中断请求，停止提交并收尾在途计数"
                )
                running_futures, succeeded_tasks, failed_tasks, got = _collect_done_futures(
                    running_futures, succeeded_tasks, failed_tasks
                )
                if got:
                    _sync_stats(len(running_futures))
                leftover = len(running_futures)
                if leftover:
                    failed_tasks += leftover
                    running_futures.clear()
                    controller.log_plain(
                        f"[Signal][WARN] 中断时放弃 {leftover} 个在途任务（记为失败）"
                    )
                _sync_stats(0)
                break

            time.sleep(0.2)
    except KeyboardInterrupt:
        _sync_stats(len(running_futures))
        controller.log_plain("[Signal][WARN] run_concurrent_flows 收到 Ctrl+C，停止继续提交任务")
        try:
            running_futures, succeeded_tasks, failed_tasks, _ = _collect_done_futures(
                running_futures, succeeded_tasks, failed_tasks
            )
            leftover = len(running_futures)
            if leftover:
                failed_tasks += leftover
                running_futures.clear()
        except Exception:
            pass
        _sync_stats(0)
        _RUNTIME['interrupt_requested'] = True
    finally:
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            executor.shutdown(wait=False)
        except Exception:
            pass

    elapsed_batch = time.time() - t_batch_start
    controller.update_runtime_stats(
        submitted=task_counter,
        running=0,
        succeeded=base_ok + succeeded_tasks,
        failed=base_fail + failed_tasks,
        started_at=run_started,
    )
    if not interrupt_requested():
        for line in build_summary_lines(controller, display_total, succeeded_tasks, failed_tasks, elapsed_batch):
            controller.log_plain(line)
    return succeeded_tasks, failed_tasks


if __name__ == "__main__":
    atexit.register(_cleanup_browser_profiles_on_exit)
    for _sig in (getattr(signal, 'SIGINT', None), getattr(signal, 'SIGTERM', None), getattr(signal, 'SIGBREAK', None)):
        if _sig is None:
            continue
        try:
            signal.signal(_sig, _request_interrupt)
        except Exception:
            pass

    with open('config.json', 'r', encoding='utf-8') as f:
        raw = f.read()

    lines = [line for line in raw.split('\n') if not line.strip().startswith('//')]
    data = json.loads('\n'.join(lines))

    browser_cfg = data.get('browser') or {}
    profiles_root = (browser_cfg.get('user_data_root') or '').strip() or DEFAULT_BROWSER_PROFILES
    _RUNTIME['profiles_root'] = profiles_root
    OutlookController.clear_browser_profiles_dir(profiles_root, log_fn=None)

    tasks = max(1, int(data["tasks"]))
    raw_success = data.get("success_tasks")
    success_tasks = None if raw_success is None else max(1, int(raw_success))
    concurrent_flows = data["concurrent_flows"]
    batch_success_limit = max(1, int(data.get("batch_success_limit", 300)))

    total_succeeded = 0
    total_failed = 0
    total_submitted = 0
    total_elapsed = 0.0
    batch_index = 0
    interrupted = False
    selected_controller = None
    run_started_at = time.time()

    try:
        while True:
            remaining_tasks = tasks - total_submitted
            if remaining_tasks <= 0:
                break
            if success_tasks is not None and total_succeeded >= success_tasks:
                break

            remaining_success = None if success_tasks is None else (success_tasks - total_succeeded)
            if remaining_success is not None and remaining_success <= 0:
                break

            if remaining_success is None:
                batch_target = batch_success_limit
            else:
                batch_target = min(batch_success_limit, remaining_success)

            batch_index += 1
            selected_controller = OutlookController(data)
            _RUNTIME['controller'] = selected_controller
            _RUNTIME['profiles_root'] = selected_controller.browser_user_data_root
            _RUNTIME['cleaned'] = False
            selected_controller.set_progress_base(total_succeeded, total_failed, run_started_at)
            if batch_index == 1:
                selected_controller.log_plain(f"[Log] 本次日志文件: {selected_controller.log_path}")
                selected_controller.log_plain(
                    "[Batch] 代理为固定出口 IP；批次重启仅刷新程序内权重/统计，不会更换外部出口 IP"
                )
                selected_controller.log_plain(
                    f"[Batch] 全局结束条件: tasks={tasks} 或 success_tasks="
                    f"{success_tasks if success_tasks is not None else 'null(不限)'} 任一达标即停; "
                    f"batch_success_limit={batch_success_limit}"
                )
                selected_controller.log_plain(
                    "[Batch] 满 batch_success_limit 后清 IP/代理权重并开下一批；"
                    "累计成功/失败/耗时/[进度] 连续累加，不因换批归零"
                )
            rem_s = remaining_success if remaining_success is not None else "unlimited"
            selected_controller.log_plain(
                f"[Batch] start index={batch_index} batch_success_target={batch_target} "
                f"remaining_tasks={remaining_tasks} remaining_success={rem_s} "
                f"cumulative_success={total_succeeded} cumulative_submitted={total_submitted}"
            )

            batch_succeeded = 0
            batch_failed = 0
            batch_interrupted = False
            timed_out = False

            try:
                batch_succeeded, batch_failed, timed_out = run_batch_with_timeout(
                    selected_controller,
                    concurrent_flows,
                    tasks=remaining_tasks,
                    success_tasks=batch_target,
                    task_offset=total_submitted,
                    progress_total=tasks,
                    progress_base_succeeded=total_succeeded,
                    progress_base_failed=total_failed,
                    run_started_at=run_started_at,
                )
                if timed_out:
                    selected_controller.log_plain(
                        "[Timeout] Batch cancelled at 5 min mark. "
                        "Running token recovery pass on failed accounts..."
                    )
                    run_token_recovery_pass(data, selected_controller)
                    interrupted = True
                    batch_interrupted = True
                elif not interrupt_requested():
                    # Normal end — still recover any failed OAuth accounts
                    run_token_recovery_pass(data, selected_controller)

                if interrupt_requested():
                    batch_interrupted = True
                    interrupted = True
            except KeyboardInterrupt:
                interrupted = True
                batch_interrupted = True
                _RUNTIME['interrupt_requested'] = True
                selected_controller.log_plain(
                    "[Signal][WARN] 检测到 Ctrl+C，准备写入中断汇总并清理资源"
                )
                if batch_succeeded == 0 and batch_failed == 0:
                    snapshot = selected_controller.get_runtime_stats()
                    cum_ok = snapshot.get('succeeded', total_succeeded)
                    cum_fail = snapshot.get('failed', total_failed)
                    batch_succeeded = max(0, int(cum_ok) - total_succeeded)
                    batch_failed = max(0, int(cum_fail) - total_failed)

            batch_elapsed = time.time() - run_started_at - total_elapsed
            if batch_elapsed < 0:
                batch_elapsed = 0.0

            if batch_interrupted:
                selected_controller.log_plain(
                    "[Signal][WARN] 中断汇总：以下为当前批次/累计统计（在途任务可能未完全计入成功）"
                )
                for line in build_summary_lines(
                    selected_controller, tasks, batch_succeeded, batch_failed, batch_elapsed, interrupted=True
                ):
                    selected_controller.log_plain(line)

            total_succeeded += batch_succeeded
            total_failed += batch_failed
            batch_done = batch_succeeded + batch_failed
            total_submitted += batch_done
            total_elapsed += batch_elapsed
            for line in build_cumulative_lines(total_succeeded, total_failed, total_elapsed, batch_index):
                selected_controller.log_plain(line)

            if interrupted:
                selected_controller.log_plain(
                    f"[Batch] 中断退出 total_success={total_succeeded} total_failed={total_failed} "
                    f"total_submitted={total_submitted} batches={batch_index} "
                    f"elapsed={total_elapsed / 60:.1f}min"
                )
                selected_controller.log_plain(f"[Log] 已写入: {selected_controller.log_path}")
                selected_controller.log_plain("[Signal][WARN] 开始清理浏览器与 browser_profiles…")
                try:
                    selected_controller.clean_up(type="all_browser")
                except Exception:
                    pass
                _RUNTIME['cleaned'] = True
                break

            try:
                selected_controller.clean_up(type="all_browser")
            except Exception:
                pass
            _RUNTIME['cleaned'] = True

            if success_tasks is not None and total_succeeded >= success_tasks:
                selected_controller.log_plain(
                    f"[Batch] stop: success_tasks 达标 ({total_succeeded}/{success_tasks})"
                )
                break
            if total_submitted >= tasks:
                selected_controller.log_plain(
                    f"[Batch] stop: tasks 达标 ({total_submitted}/{tasks})"
                )
                break
            if batch_done <= 0:
                selected_controller.log_plain("[Batch] stop: 本批无完成任务，避免空转")
                break

            OutlookController.reset_shared_state()
            selected_controller.log_plain(
                f"[Batch] reset index={batch_index} "
                f"cumulative_success={total_succeeded} cumulative_failed={total_failed} "
                f"cumulative_submitted={total_submitted}"
            )

        if selected_controller and not interrupted:
            selected_controller.log_plain(
                f"[Batch] 结束 total_success={total_succeeded} total_failed={total_failed} "
                f"total_submitted={total_submitted} batches={batch_index} "
                f"elapsed={total_elapsed / 60:.1f}min"
            )
            selected_controller.log_plain(f"[Log] 已写入: {selected_controller.log_path}")
    except KeyboardInterrupt:
        interrupted = True
        _RUNTIME['interrupt_requested'] = True
        ctrl = _RUNTIME.get('controller') or selected_controller
        if ctrl is not None:
            try:
                ctrl.log_plain("[Signal][WARN] 主循环外收到 Ctrl+C，写入可用汇总后退出")
                snap = ctrl.get_runtime_stats()
                cum_ok = int(snap.get('succeeded', total_succeeded) or total_succeeded)
                cum_fail = int(snap.get('failed', total_failed) or total_failed)
                if cum_ok >= total_succeeded:
                    show_ok, show_fail = cum_ok, cum_fail
                else:
                    show_ok, show_fail = total_succeeded, total_failed
                show_done = show_ok + show_fail
                elapsed = time.time() - run_started_at
                for line in build_cumulative_lines(show_ok, show_fail, elapsed, max(batch_index, 1)):
                    ctrl.log_plain(line)
                ctrl.log_plain(
                    f"[Batch] 中断退出 total_success={show_ok} total_failed={show_fail} "
                    f"total_submitted={show_done} batches={batch_index} "
                    f"elapsed={elapsed / 60:.1f}min"
                )
                if getattr(ctrl, 'log_path', None):
                    ctrl.log_plain(f"[Log] 已写入: {ctrl.log_path}")
            except Exception:
                pass
    finally:
        try:
            _cleanup_browser_profiles_on_exit()
        except Exception:
            pass
