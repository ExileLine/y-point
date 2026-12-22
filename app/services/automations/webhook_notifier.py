# @Time    : 2026-12-15 10:05:00
# @Author  : yangyuexiong
# @File    : webhook_notifier.py

"""定时自动化 Agent 任务群机器人 Webhook 推送器（支持飞书 / 企微 / 钉钉 / Slack / 自定义 HMAC 签名与 SSRF 防护）。"""

import base64
import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

import httpx
from loguru import logger

from app.runtime.harness.web_toolset import validate_public_http_url


def mask_webhook_url(raw_url: str | None) -> str | None:
    """脱敏展示 Webhook URL，隐藏路径尾段 token 与查询密钥参数。"""
    url = (raw_url or "").strip()
    if not url:
        return None
    try:
        parsed = urlparse(url)
        masked_path = parsed.path or ""
        parts = masked_path.split("/")
        if len(parts) > 1 and len(parts[-1]) > 8:
            tail = parts[-1]
            parts[-1] = f"{tail[:4]}****{tail[-4:]}"
            masked_path = "/".join(parts)
        masked_query = ""
        if parsed.query:
            q_pairs = []
            for k, v in parse_qsl(parsed.query, keep_blank_values=True):
                if len(v) > 6:
                    q_pairs.append((k, f"{v[:3]}****{v[-3:]}"))
                else:
                    q_pairs.append((k, "****"))
            masked_query = urlencode(q_pairs)
        return urlunparse((parsed.scheme, parsed.netloc, masked_path, "", masked_query, ""))
    except Exception:
        return url[:16] + "****"


def should_send_notification(
    notify_policy: str,
    *,
    run_state: str,
    summary: str,
    keywords: list[str] | None = None,
) -> tuple[bool, str]:
    """根据推送策略判定本次执行是否应当触发 Webhook 推送。"""
    policy = (notify_policy or "always").strip().lower()
    is_failed = run_state != "completed"
    if policy == "always":
        return True, "always"
    if policy == "on_error":
        return (True, "run_failed") if is_failed else (False, "completed_silent")
    if policy == "on_keyword":
        if is_failed:
            return True, "run_failed"
        low_summary = (summary or "").lower()
        for kw in keywords or []:
            clean_kw = str(kw or "").strip()
            if clean_kw and clean_kw.lower() in low_summary:
                return True, f"keyword:{clean_kw}"
        return False, "no_keyword_matched"
    return True, "default"


def _feishu_sign(timestamp_sec: str, secret: str) -> str:
    string_to_sign = f"{timestamp_sec}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _dingtalk_sign(timestamp_ms: str, secret: str) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return quote_plus(base64.b64encode(digest).decode("utf-8"))


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = (text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return text or ""
    return raw[: max(64, max_bytes - 32)].decode("utf-8", errors="ignore") + "\n\n...[内容已截断]"


def build_webhook_request(
    *,
    webhook_type: str,
    webhook_url: str,
    task_uid: str,
    task_name: str,
    agent_name: str,
    run_uid: str | None,
    session_uid: str | None,
    run_state: str,
    summary: str,
    duration_ms: int | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    triggered_at: str | None = None,
    secret: str | None = None,
    share_url: str | None = None,
    session_url: str | None = None,
    is_test: bool = False,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """按不同群机器人协议构造目标 URL、请求头与 JSON 载荷。"""
    wtype = (webhook_type or "custom").strip().lower()
    is_ok = run_state == "completed"
    status_label = "测试推送" if is_test else ("执行成功" if is_ok else f"执行异常 ({run_state})")
    dur_str = f"{duration_ms / 1000:.2f}s" if duration_ms and duration_ms >= 1000 else (f"{duration_ms}ms" if duration_ms else "-")
    art_names = [str(a.get("name") or a.get("artifact_uid") or "") for a in (artifacts or []) if isinstance(a, dict)]
    art_line = f"\n**产出产物**：{'、'.join(art_names[:5])}" if art_names else ""
    clean_summary = (summary or "无输出摘要").strip()
    meta_line = f"Agent：{agent_name} ｜ 状态：{status_label} ｜ 耗时：{dur_str}"
    if triggered_at:
        meta_line += f" ｜ 时间：{triggered_at}"

    clean_share_url = (share_url or "").strip() or None
    clean_session_url = (session_url or "").strip() or None
    share_is_http = bool(clean_share_url and clean_share_url.startswith(("http://", "https://")))
    session_is_http = bool(clean_session_url and clean_session_url.startswith(("http://", "https://")))

    md_links: list[str] = []
    slack_links: list[str] = []
    if clean_share_url:
        if share_is_http:
            md_links.append(f"[📄 免登录查看报告与下载产物]({clean_share_url})")
            slack_links.append(f"<{clean_share_url}|📄 免登录查看报告与下载产物>")
        else:
            md_links.append(f"📄 报告只读分享路径：`{clean_share_url}`")
            slack_links.append(f"📄 报告只读分享路径：`{clean_share_url}`")
    if clean_session_url:
        if session_is_http:
            md_links.append(f"[🔗 打开工作台会话]({clean_session_url})")
            slack_links.append(f"<{clean_session_url}|🔗 打开工作台会话>")
        else:
            md_links.append(f"🔗 工作台会话路径：`{clean_session_url}`")
            slack_links.append(f"🔗 工作台会话路径：`{clean_session_url}`")
    md_links_block = f"\n\n{' ｜ '.join(md_links)}" if md_links else ""
    slack_links_block = f"\n\n{' ｜ '.join(slack_links)}" if slack_links else ""

    target_url = webhook_url.strip()
    headers: dict[str, str] = {"Content-Type": "application/json; charset=utf-8"}
    clean_secret = (secret or "").strip()

    if wtype == "feishu":
        feishu_note = "" if (share_is_http or session_is_http) else md_links_block
        md_body = _truncate_utf8(f"{meta_line}{art_line}\n\n---\n\n{clean_summary}", 3400) + feishu_note
        elements: list[dict[str, Any]] = [
            {"tag": "markdown", "content": md_body},
        ]
        feishu_actions: list[dict[str, Any]] = []
        if share_is_http and clean_share_url:
            feishu_actions.append(
                {
                    "tag": "button",
                    "type": "primary",
                    "text": {"tag": "plain_text", "content": "📄 免登录查看报告与下载产物"},
                    "url": clean_share_url,
                }
            )
        if session_is_http and clean_session_url:
            feishu_actions.append(
                {
                    "tag": "button",
                    "type": "default",
                    "text": {"tag": "plain_text", "content": "🔗 打开工作台会话"},
                    "url": clean_session_url,
                }
            )
        if feishu_actions:
            elements.append({"tag": "action", "actions": feishu_actions})
        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": "blue" if is_test else ("green" if is_ok else "red"),
                    "title": {"tag": "plain_text", "content": f"[Y-Point] {task_name} · {status_label}"},
                },
                "elements": elements,
            },
        }
        if clean_secret:
            ts_sec = str(int(time.time()))
            payload["timestamp"] = ts_sec
            payload["sign"] = _feishu_sign(ts_sec, clean_secret)
        return target_url, headers, payload

    if wtype == "wecom":
        content = _truncate_utf8(
            f"### [Y-Point] {task_name} · {status_label}\n> {meta_line}{art_line}\n\n{clean_summary}",
            3400,
        ) + md_links_block
        return target_url, headers, {"msgtype": "markdown", "markdown": {"content": content}}

    if wtype == "dingtalk":
        text = _truncate_utf8(
            f"### [Y-Point] {task_name} · {status_label}\n> {meta_line}{art_line}\n\n{clean_summary}",
            3400,
        ) + md_links_block
        if clean_secret:
            ts_ms = str(int(time.time() * 1000))
            sign = _dingtalk_sign(ts_ms, clean_secret)
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}timestamp={ts_ms}&sign={sign}"
        return target_url, headers, {
            "msgtype": "markdown",
            "markdown": {"title": f"[Y-Point] {task_name}", "text": text},
        }

    if wtype == "slack":
        slack_text = _truncate_utf8(
            f"*[Y-Point] {task_name} · {status_label}*\n_{meta_line}_{art_line}\n\n{clean_summary}",
            2500,
        ) + slack_links_block
        return target_url, headers, {
            "text": f"[Y-Point] {task_name} · {status_label}",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": slack_text}},
            ],
        }

    # custom 通用 JSON Webhook
    payload = {
        "event": "scheduled_task.test" if is_test else "scheduled_task.finished",
        "task_uid": task_uid,
        "task_name": task_name,
        "agent_name": agent_name,
        "run_uid": run_uid,
        "session_uid": session_uid,
        "state": run_state,
        "summary": clean_summary[:6000],
        "duration_ms": duration_ms,
        "artifacts": artifacts or [],
        "share_url": clean_share_url,
        "session_url": clean_session_url,
        "triggered_at": triggered_at,
    }
    if clean_secret:
        raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sig = hmac.new(clean_secret.encode("utf-8"), raw_body, digestmod=hashlib.sha256).hexdigest()
        headers["X-YPoint-Signature"] = f"sha256={sig}"
    return target_url, headers, payload


async def send_webhook_notification(
    *,
    webhook_type: str,
    webhook_url: str,
    task_uid: str,
    task_name: str,
    agent_name: str,
    run_uid: str | None,
    session_uid: str | None,
    run_state: str,
    summary: str,
    duration_ms: int | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    triggered_at: str | None = None,
    secret: str | None = None,
    share_url: str | None = None,
    session_url: str | None = None,
    is_test: bool = False,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """安全校验 Webhook 地址并发送群机器人通知。"""
    wtype = (webhook_type or "custom").strip().lower()
    ok, err = await validate_public_http_url(webhook_url)
    if not ok:
        return {"ok": False, "status_code": None, "error": f"Webhook URL 安全校验未通过：{err}", "channel": wtype}

    target_url, headers, payload = build_webhook_request(
        webhook_type=wtype,
        webhook_url=webhook_url,
        task_uid=task_uid,
        task_name=task_name,
        agent_name=agent_name,
        run_uid=run_uid,
        session_uid=session_uid,
        run_state=run_state,
        summary=summary,
        duration_ms=duration_ms,
        artifacts=artifacts,
        triggered_at=triggered_at,
        secret=secret,
        share_url=share_url,
        session_url=session_url,
        is_test=is_test,
    )
    client_kwargs: dict[str, Any] = {"timeout": 12.0, "follow_redirects": False}
    if http_transport is not None:
        client_kwargs["transport"] = http_transport

    try:
        raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(target_url, content=raw_bytes, headers=headers)
        if resp.status_code >= 400:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "error": f"Webhook 返回 HTTP {resp.status_code}：{(resp.text or '')[:200]}",
                "channel": wtype,
            }
        # 检查飞书 / 企微 / 钉钉业务错误码（HTTP 200 但 errcode / code != 0）
        try:
            body = resp.json()
            if isinstance(body, dict):
                errcode = body.get("errcode")
                code = body.get("code")
                if errcode not in (None, 0) or code not in (None, 0):
                    msg = body.get("errmsg") or body.get("msg") or str(body)[:180]
                    return {
                        "ok": False,
                        "status_code": resp.status_code,
                        "error": f"群机器人接口拒绝：{msg}",
                        "channel": wtype,
                    }
        except Exception:
            pass
        return {"ok": True, "status_code": resp.status_code, "error": None, "channel": wtype}
    except Exception as exc:
        logger.warning(f"定时任务 Webhook 推送失败: task_uid={task_uid}, type={webhook_type}, err={type(exc).__name__}: {exc}")
        return {
            "ok": False,
            "status_code": None,
            "error": f"推送请求异常（{type(exc).__name__}）：{str(exc)[:180]}",
            "channel": wtype,
        }
