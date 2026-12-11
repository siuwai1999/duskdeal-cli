"""``duskdeal setup`` — one-time credential import and status check.

Users never need to decompile the OPENPOINT app themselves:

- The mall key is an app-wide constant bundled with this CLI
  (``auth.get_mall_key()``; a maintainer refreshes it with
  ``scripts/extract_mall_key.py`` when the app updates).
- The per-user MID/GID are recovered by decrypting one member token
  (``mid_v``) captured from the user's own app session — from a
  Reqable/mitm HAR file, a pasted WebView URL, or an AccessToken JWT
  copied from their own traffic.

``setup import`` writes a gitignored ``mall.env`` (default:
``~/.config/duskdeal/mall.env``, or ``./mall.env`` if that already
exists) which the auth layer loads automatically thereafter.
"""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from adapters.seven_eleven_tw import auth
from output.json import emit, emit_error


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "setup", help="one-time credential import and status (no decompilation needed)"
    )
    sub = parser.add_subparsers(dest="setup_command", required=True)

    import_parser = sub.add_parser(
        "import", help="import MID/GID from a captured mid_v or AccessToken"
    )
    source = import_parser.add_mutually_exclusive_group(required=False)
    source.add_argument("--har", help="path to a Reqable/mitm HAR capture file")
    source.add_argument("--mid-v", help="a captured mid_v value or full WebView URL")
    source.add_argument("--access-token", help="a captured LoveFood AccessToken JWT")
    source.add_argument(
        "--prefs",
        help="directory containing (or single file of) the app's "
        "SharedPreferences XML (no packet capture; requires a rooted "
        "device to read /data/data/.../shared_prefs)",
    )
    source.add_argument(
        "--from-device",
        action="store_true",
        help="read SharedPreferences directly via `adb shell su -c cat` "
        "(requires adb + rooted device with the OPENPOINT app logged in)",
    )
    import_parser.add_argument("--mid", help="MID value (must be given together with --gid)")
    import_parser.add_argument("--gid", help="GID value (must be given together with --mid)")
    import_parser.add_argument(
        "--out",
        help="where to write mall.env (default: ~/.config/duskdeal/mall.env, "
        "or ./mall.env if it already exists)",
    )
    import_parser.add_argument(
        "--force", action="store_true", help="overwrite an existing mall.env"
    )
    import_parser.set_defaults(func=run_import)

    login_parser = sub.add_parser(
        "login",
        help="log in to OPENPOINT interactively (mobile + password + captcha + SMS OTP) "
        "and import your MID/GID — no packet capture needed",
    )
    login_parser.add_argument("--mobile", help="mobile number (prompted if omitted)")
    login_parser.add_argument("--mobile-country", default="886")
    login_parser.add_argument(
        "--out",
        help="where to write mall.env (default: ~/.config/duskdeal/mall.env, "
        "or ./mall.env if it already exists)",
    )
    login_parser.add_argument(
        "--force", action="store_true", help="overwrite an existing mall.env"
    )
    login_parser.set_defaults(func=run_login)

    show_parser = sub.add_parser(
        "show", help="show which credential sources are configured (lengths only)"
    )
    show_parser.set_defaults(func=run_show)


def _default_out_path() -> Path:
    local = Path("mall.env")
    if local.exists():
        return local
    return Path.home() / ".config" / "duskdeal" / "mall.env"


def _read_prefs_texts(path: Path) -> dict[str, str]:
    if path.is_dir():
        files = sorted(path.glob("*.xml"))
        if not files:
            raise auth.SevenElevenAuthError(f"no .xml files found in {path}")
        return {
            f.name: f.read_text(encoding="utf-8", errors="replace") for f in files
        }
    if path.is_file():
        return {path.name: path.read_text(encoding="utf-8", errors="replace")}
    raise auth.SevenElevenAuthError(f"prefs path not found: {path}")


def _read_device_prefs() -> dict[str, str]:
    """Read the app's SharedPreferences XML via adb + su (root required)."""
    adb = shutil.which("adb")
    if not adb:
        raise auth.SevenElevenAuthError(
            "adb not found in PATH; install Android platform-tools first"
        )
    texts: dict[str, str] = {}
    for filename in (f"{auth._PREFS_FILE_MID}.xml", f"{auth._PREFS_FILE_GID}.xml"):
        remote = f"/data/data/tw.net.pic.m.openpoint/shared_prefs/{filename}"
        result = subprocess.run(
            [adb, "shell", "su", "-c", f"cat {remote}"],
            capture_output=True,
            timeout=30,
        )
        if result.returncode != 0 or not result.stdout:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            raise auth.SevenElevenAuthError(
                f"could not read {filename} via `adb shell su -c cat` "
                f"(device connected and rooted?): {detail[:200]}"
            )
        texts[filename] = result.stdout.decode("utf-8", errors="replace")
    return texts


def _resolve_mid_gid(args: argparse.Namespace) -> tuple[str, str]:
    if args.har:
        try:
            member_token = auth.extract_mid_v_from_har(args.har)
        except (OSError, ValueError, auth.SevenElevenAuthError):
            # Fall back to the AccessToken issued in the same capture:
            # its JWT claims carry the same MID/GID.
            access_token = auth.extract_access_token_from_har(args.har)
            return auth.member_ids_from_access_token(access_token)
        payload = auth.decrypt_member_token(member_token)
        return payload["MID"], payload["GID"]
    if args.mid_v:
        payload = auth.decrypt_member_token(auth.normalize_member_token(args.mid_v))
        return payload["MID"], payload["GID"]
    if args.prefs:
        return auth.mid_gid_from_prefs(_read_prefs_texts(Path(args.prefs)))
    if args.from_device:
        return auth.mid_gid_from_prefs(_read_device_prefs())
    return auth.member_ids_from_access_token(args.access_token)


def _write_mall_env(
    out_path: Path, mall_key: str, mid: str, gid: str, *, force: bool, action: str
) -> int:
    if out_path.exists() and not force:
        emit_error(
            "file_exists",
            f"{out_path} already exists; re-run with --force to overwrite it",
        )
        return 2
    out_path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "# duskdeal-cli credentials — keep local, never commit/share.\n"
        f"export DUSKDEAL_711_MALL_KEY='{mall_key}'\n"
        f"export DUSKDEAL_711_MID='{mid}'\n"
        f"export DUSKDEAL_711_GID='{gid}'\n"
    )
    out_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass
    emit(
        {
            "command": "setup",
            "action": action,
            "out": str(out_path),
            "mall_key_length": len(mall_key),
            "mid_length": len(mid),
            "gid_length": len(gid),
        }
    )
    return 0


def run_import(args: argparse.Namespace) -> int:
    out_path = Path(args.out).expanduser() if args.out else _default_out_path()
    mall_key = auth.get_mall_key()
    if not mall_key:
        emit_error(
            "not_configured",
            "no mall key available (bundled default missing and none in env/mall.env)",
        )
        return 2

    has_other_source = any(
        [
            args.har,
            args.mid_v,
            args.access_token,
            args.prefs,
            args.from_device,
        ]
    )
    try:
        if args.mid or args.gid:
            if not (args.mid and args.gid):
                emit_error(
                    "usage",
                    "--mid and --gid must be given together",
                )
                return 2
            if has_other_source:
                emit_error(
                    "usage",
                    "give either --mid/--gid or one capture source, not both",
                )
                return 2
            mid, gid = args.mid, args.gid
        elif has_other_source:
            mid, gid = _resolve_mid_gid(args)
        else:
            emit_error(
                "usage",
                "one import source is required: --har, --mid-v, "
                "--access-token, --prefs, --from-device, or --mid together with --gid",
            )
            return 2
    except (auth.SevenElevenAuthError, OSError, ValueError, subprocess.SubprocessError) as exc:
        emit_error("import_failed", str(exc))
        return 2

    return _write_mall_env(out_path, mall_key, mid, gid, force=args.force, action="import")


def _prompt(text: str) -> str:
    print(text, file=sys.stderr, end="", flush=True)
    return sys.stdin.readline().strip()


def _open_image(path: Path) -> None:
    opener = shutil.which("xdg-open") or shutil.which("open")
    try:
        if opener:
            subprocess.Popen(
                [opener, str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif os.name == "nt":  # pragma: no cover - Windows only
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        pass


def _validate_via_exchange(mall_key: str, mid: str, gid: str) -> str:
    """Try each plausible GID form in a real token exchange; return the winner."""
    variants: list[str] = []
    for cand in (
        gid,
        gid[3:] if gid.startswith("GID") else None,
        "GID" + gid if gid.isdigit() else None,
    ):
        if cand and cand not in variants:
            variants.append(cand)
    errors = []
    for cand in variants:
        member_token = auth._generate_mid_v(mall_key, mid, cand)
        try:
            auth.exchange_member_token(member_token=member_token)
            return cand
        except auth.SevenElevenAuthError as exc:
            errors.append(str(exc))
    raise auth.SevenElevenAuthError(
        "extracted MID/GID failed exchange validation: " + " | ".join(errors)
    )


def run_login(args: argparse.Namespace) -> int:
    """Interactive OPENPOINT web login -> import MID/GID.

    The password is read with getpass (never echoed, never stored,
    never accepted as a CLI argument), the captcha image is shown for
    the user to read, and the SMS OTP is prompted. Nothing is sent
    anywhere except the official OPENPOINT login endpoints.
    """
    out_path = Path(args.out).expanduser() if args.out else _default_out_path()
    mall_key = auth.get_mall_key()
    if not mall_key:
        emit_error(
            "not_configured",
            "no mall key available (bundled default missing and none in env/mall.env)",
        )
        return 2

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
            )
        }
    )

    mobile = args.mobile or _prompt("Mobile number (e.g. 0912345678): ")
    password = getpass.getpass("Password: ", stream=sys.stderr)

    validate_payload = None
    captcha_text = ""
    for _attempt in range(3):
        try:
            image = auth.web_login_captcha(session)
        except Exception as exc:
            emit_error("login_failed", f"could not fetch captcha: {exc}")
            return 2
        with tempfile.NamedTemporaryFile(
            suffix=".jpg", delete=False
        ) as tmp:
            tmp.write(image)
            captcha_path = Path(tmp.name)
        print(f"Captcha image: {captcha_path}", file=sys.stderr)
        _open_image(captcha_path)
        captcha_text = _prompt("Captcha text: ")
        try:
            validate_payload = auth.web_login_validate(
                session, args.mobile_country, mobile, password, captcha_text
            )
            break
        except auth.WebLoginError as exc:
            if exc.code_id in auth.CAPTCHA_ERROR_CODES:
                print(f"Captcha rejected ({exc.code_id}); try again.", file=sys.stderr)
                continue
            emit_error("login_failed", str(exc))
            return 2
        except auth.SevenElevenAuthError as exc:
            emit_error("login_failed", str(exc))
            return 2
    if validate_payload is None:
        emit_error("login_failed", "captcha failed after 3 attempts")
        return 2

    try:
        auth.web_login_sms_resend(session, args.mobile_country, mobile)
    except Exception:
        pass  # validate may already have sent the SMS

    sms_code = _prompt("SMS OTP code sent to your phone: ")
    try:
        login_payload = auth.web_login_do_login(
            session, args.mobile_country, mobile, password, captcha_text, sms_code
        )
        def _save_debug(filename: str, text: str) -> None:
            try:
                debug_dir = Path.home() / ".local" / "state" / "duskdeal"
                debug_dir.mkdir(parents=True, exist_ok=True)
                target = debug_dir / filename
                target.write_text(text, encoding="utf-8")
                print(f"Saved account page for diagnosis: {target}", file=sys.stderr)
            except OSError as exc:
                print(f"Could not save debug page {filename}: {exc}", file=sys.stderr)

        mid, gid = auth.extract_member_ids_from_session(
            session,
            payloads=[validate_payload, login_payload],
            debug_sink=_save_debug,
        )
    except (auth.SevenElevenAuthError, OSError, ValueError) as exc:
        emit_error("login_failed", str(exc))
        return 2

    try:
        gid = _validate_via_exchange(mall_key, mid, gid)
    except (auth.SevenElevenAuthError, OSError, ValueError) as exc:
        emit_error("login_failed", str(exc))
        return 2

    return _write_mall_env(
        out_path, mall_key, mid, gid, force=args.force, action="login"
    )


def run_show(args: argparse.Namespace) -> int:
    emit({"command": "setup", "action": "show", "credentials": auth.credential_status()})
    return 0
