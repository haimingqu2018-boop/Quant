"""可选的网络通知（webhook）。默认关闭，且关闭时**一次网络调用都不发**。

`config/notify.toml`：

    enabled = false          # 关掉时只写本地文件，不碰网络
    url = ""                 # webhook 地址；留空等于没配，同样不发
    min_level = "warn"       # info / warn / error：低于这个级别不外发
    include_amounts = false  # true 才会把金额写进正文（默认金额与数量抹成 ▮）
    timeout = 5.0

本机没有可打的端点，所以真实外发这条路**在第 8 轮无法验证**：`_post` 里标了 `# UNVERIFIED:`，
测试用注入的假 sender。送达不做任何保证——发送失败只记在通知自己的返回值里，
不影响每日流程的退出码（不能因为通知挂了把记账拖成失败）。
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from quant import paths

LEVELS = ("info", "warn", "error")
TEMPLATE = """\
# 网络通知（可选）。默认全部关闭：不启用时告警只写本地 alerts/alerts.jsonl，一次网络请求都不发。
[notify]
enabled = false
url = ""                 # webhook 地址，例如 https://hooks.example.com/xxx
min_level = "warn"       # info / warn / error：低于这个级别不外发
include_amounts = false  # 默认不带金额明细
timeout = 5.0            # 秒
"""


class NotifyError(ValueError):
    pass


@dataclass(frozen=True)
class NotifyConfig:
    enabled: bool = False
    url: str = ""
    min_level: str = "warn"
    include_amounts: bool = False
    timeout: float = 5.0

    def sendable(self, level: str) -> bool:
        """当前配置下，这个级别要不要走网络。"""
        if not self.enabled or not self.url:
            return False
        if level not in LEVELS or self.min_level not in LEVELS:
            return False
        return LEVELS.index(level) >= LEVELS.index(self.min_level)


def notify_path() -> Path:
    return paths.config_dir() / "notify.toml"


def load(path: Path | None = None) -> NotifyConfig:
    target = path or notify_path()
    if not target.exists():
        return NotifyConfig()
    try:
        raw = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise NotifyError(f"config/notify.toml 读不出来：{exc}") from exc
    section = raw.get("notify", {})
    unknown = set(section) - {"enabled", "url", "min_level", "include_amounts", "timeout"}
    if unknown:
        raise NotifyError(f"config/notify.toml 里有不认识的配置项：{'、'.join(sorted(unknown))}")
    if not isinstance(section.get("enabled", False), bool):
        raise NotifyError("config/notify.toml 的 enabled 只能是 true / false")
    url = section.get("url", "")
    if not isinstance(url, str):
        raise NotifyError("config/notify.toml 的 url 必须是字符串")
    if url and not url.startswith(("http://", "https://")):
        raise NotifyError("config/notify.toml 的 url 必须是 http(s) 地址")
    level = section.get("min_level", "warn")
    if level not in LEVELS:
        raise NotifyError(f"config/notify.toml 的 min_level 只能是 {'、'.join(LEVELS)}")
    timeout = section.get("timeout", 5.0)
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not 0 < float(timeout) <= 60
    ):
        raise NotifyError("config/notify.toml 的 timeout 要在 0 到 60 秒之间")
    return NotifyConfig(
        enabled=bool(section.get("enabled", False)),
        url=url,
        min_level=level,
        include_amounts=bool(section.get("include_amounts", False)),
        timeout=float(timeout),
    )


def ensure_template(path: Path | None = None) -> Path:
    """没有就写一份默认（关闭）的配置，有则原样保留。命令行提示用。"""
    target = path or notify_path()
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(TEMPLATE, encoding="utf-8")
    return target


_MONEY = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:万元|元|股|份|手|张)")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")


def hide_amounts(text: str) -> str:
    """把金额与数量抹成 ▮，句子骨架留着。

    只抹带钱/量词的数字和千分位数字：股票代码（510300.SH）、日期、百分比都不带这些单位，
    照发——排查时总得知道是哪只标的、哪一天。
    """
    return _THOUSANDS.sub("▮", _MONEY.sub("▮", text))


def text_for(alert, include_amounts: bool = False) -> str:
    """外发正文。默认不带账号，也不带金额明细：金额由 `hide_amounts` 抹掉，不是靠截断。

    账户名会出现在标题和 key 里（`replay_mismatch/<账户>`），不带账号时一并抹成 ▮；
    排查时拿级别、标题和来源仍然能在本地 `quant alerts` 里找到那一条。
    """
    parts = [f"[{alert.level}] {alert.title}"]
    if alert.account:
        parts.append(f"账户：{alert.account}" if include_amounts else "有账户相关告警")
    if alert.body:
        parts.append(alert.body)
    parts.append(f"来源：{alert.source}｜key：{alert.key}")
    text = "｜".join(parts)
    if not include_amounts:
        text = hide_amounts(text)
        if alert.account:
            text = re.sub(rf"(?<!\w){re.escape(alert.account)}(?!\w)", "▮", text)
    return text[:600]


def deliver(
    alert, config: NotifyConfig | None = None, sender=None, path: Path | None = None
) -> str:
    """返回状态字符串，永不抛异常。`sender` 是给测试用的注入点。"""
    try:
        cfg = config if config is not None else load(path)
    except NotifyError as exc:
        return f"通知配置有问题，未发送：{exc}"
    if not cfg.enabled:
        return "通知未启用，只写本地文件"
    if not cfg.url:
        return "通知已启用但没有 webhook 地址，只写本地文件"
    if not cfg.sendable(alert.level):
        return f"{alert.level} 低于 min_level={cfg.min_level}，不外发"
    post = sender or _post
    try:
        return post(cfg, text_for(alert, cfg.include_amounts))
    except Exception as exc:  # noqa: BLE001 通知失败不能拖垮记账
        return f"发送失败：{type(exc).__name__}: {exc}"


def _post(config: NotifyConfig, text: str) -> str:
    """真实外发。本机没有可打端点，这条分支从未验证过。"""
    # UNVERIFIED: 第 8 轮在本机无法验证真实的 webhook 送达（没有可用端点，也不允许连外部服务）。
    # 只保证：调用到这里时 payload 已经是纯文本、超时受配置控制、失败只返回字符串。
    import urllib.request

    payload = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - 地址由用户自己写进配置，本轮不做白名单
        config.url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=config.timeout) as response:  # noqa: S310
        code = getattr(response, "status", None)
    return f"已发送，HTTP {code}"
