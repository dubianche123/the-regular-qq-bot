"""桌宠看到的 agent 状态：只读、粗粒度、不含聊天内容。

小王在 QQ 里做的事本来就落在本机文件里（status.json、state.json 的心情、按天的交互日志）。
这里把它们压成几个桌宠能演的信号：在不在线、心情、作息、群里热不热闹、刚才被@/在回/在查/在画/在录/回了什么类型。
不返回任何文字、群号、openid 或消息 ID；不调用模型、不写文件、不碰运行中的机器人。
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import time

import activation
from archive import day_key
from regular.panel_runtime import _pid_alive

EVENT_WINDOW = 600.0      # 只看最近 10 分钟发生的事
CHATTER_WINDOW = 300.0    # 群里热闹程度：最近 5 分钟收到的消息数
STATE_WINDOW = 25.0       # 「此刻在干嘛」只看最近这么久，状态停了她就自己回到日常
PROVOKED_WINDOW = 12.0    # 只演刚回完这一句的短动作，重连不补演旧账
PERCEPTION_WINDOW = 120.0 # 读图与语音按开始/结束配对；中断的进程不留下永久忙碌状态
STATUS_MAX_AGE = 120.0
TAIL_BYTES = 128 * 1024
STATE_MAX_BYTES = 8 * 1024 * 1024


def _read_json(path, limit=256 * 1024):
    try:
        path = Path(path)
        if path.stat().st_size > limit:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeError, ValueError):
        return None


def _bot(cfg, now):
    status = _read_json(cfg.STATUS_FILE)
    if not status or status.get("schema_version") != 1 or not _pid_alive(status.get("pid")):
        return "offline", False
    try:
        age = now - float(status.get("updated_at"))
    except (TypeError, ValueError):
        return "offline", False
    fresh = math.isfinite(age) and -5 <= age <= STATUS_MAX_AGE
    ready = fresh and status.get("lifecycle") == "ready"
    return ("ready" if ready else "offline"), bool(ready and status.get("gateway_connected"))


def _mood(cfg, now):
    state = _read_json(cfg.STATE_FILE, STATE_MAX_BYTES)
    return activation.mood_from_state((state or {}).get("mood"), now)


def _tail_rows(path):
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - TAIL_BYTES))
            chunk = handle.read()
    except OSError:
        return []
    lines = chunk.split(b"\n")
    if len(chunk) >= TAIL_BYTES:
        lines = lines[1:]          # the first line may be cut in half
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _event(row):
    """Map one interaction row to a content-free pet signal, or None."""
    kind = row.get("kind")
    if kind == "incoming" and row.get("at") is True and not row.get("cmd"):
        # 被 @、被喊名字、被引用是三种叫法；旧版机器人不记 call，只知道「叫到了」。
        return {"at": "mention", "name": "named", "quote": "quoted"}.get(row.get("call"), "called")
    if kind == "decision" and row.get("selected") is True:
        # 插话有没有发出去是事后才记的，不能当成一次新的回复开始。
        if row.get("route") == "banter" and row.get("reason") == "spoke":
            return None
        return "replying"
    if kind == "lookup":
        return "searching"         # 当场没查完，先回了一句「我去查查」，转后台在查
    if kind == "perception" and row.get("status") == "started":
        return {"image": "inspecting", "voice": "listening"}.get(row.get("medium"))
    if kind == "media":
        # 开始画 / 开始录：过程中就拿起速写本或麦克风；没发成（failed / unconfirmed）就放下。
        if row.get("status") == "started":
            return {"image": "drawing", "animation": "drawing", "voice": "singing"}.get(row.get("medium"))
        return "media_end"
    if kind == "delivery" and row.get("status") == "delivered":
        route = row.get("route")
        if route == "image":
            return "drew"
        if row.get("medium") == "voice":
            return "voice"
        return {"proactive": "proactive", "banter": "chimed"}.get(route, "said")
    return None


def _recent_rows(cfg, now):
    folder = Path(cfg.INTERACTION_LOG_DIR)
    days = {day_key(now - EVENT_WINDOW), day_key(now)}
    rows = []
    for day in sorted(days):
        for row in _tail_rows(folder / f"{day}.jsonl"):
            ts = row.get("ts")
            if type(ts) not in (int, float) or not math.isfinite(ts) or not now - EVENT_WINDOW <= ts <= now + 5:
                continue
            rows.append(row)
    return sorted(rows, key=lambda row: row["ts"])


def _activity(cfg, now, since):
    events, chatter = [], 0
    calls, replies = {}, {}
    for row in _recent_rows(cfg, now):
        ts = row["ts"]
        incoming = row.get("kind") == "incoming"
        if incoming and ts >= now - CHATTER_WINDOW:
            chatter += 1
        group = row.get("group")
        source = row.get("message_id" if incoming else "source_message_id")
        key = (group, source) if isinstance(group, str) and group and isinstance(source, str) and source else None
        stamp = round(float(ts), 3)
        if row.get("kind") == "provoked":
            if ts > since and ts >= now - PROVOKED_WINDOW:
                reply = replies.pop(key, None)
                if reply is not None:
                    reply["provoked"] = True
                else:
                    events.append({"kind": "provoked", "ts": stamp})
            continue
        signal = _event(row)
        if not signal:
            continue
        event = {"kind": signal, "ts": stamp}
        if key is not None:
            if incoming:
                if key in calls:
                    continue
                calls[key] = stamp
            else:
                # 对应的叫到记录可能已过游标。只带桌宠本来能看到的时间，不带任何 ID。
                event["call_at"] = calls.get(key)
        if ts > since:
            events.append(event)
            if key is not None and signal in ("said", "chimed", "voice"):
                replies[key] = event
    events.sort(key=lambda e: e["ts"])
    return events[-40:], chatter


# 桌宠状态层：把「刚才发生过什么」压成「此刻在做什么」。
# 键是 _event() 产出的信号，值是 regular/pet_brain.py 的 STATE_CLIPS 状态名。
_STATE_SIGNALS = {"replying": "reply", "singing": "listen", "searching": "inspect"}
_STATE_ENDS = frozenset({"said", "chimed", "proactive", "drew", "voice", "media_end"})


def _recent_state(cfg, now):
    """最近一段活动里，最后一个还在持续的状态；回完话/画完图就当作结束。"""
    state = None
    active = {}
    for row in _recent_rows(cfg, now):
        if row.get("kind") == "perception":
            medium = row.get("medium")
            if medium not in ("image", "voice"):
                continue
            key = row.get("event_id") if row.get("status") == "started" else row.get("activity")
            if not isinstance(key, str) or not key:
                continue
            if row.get("status") == "started" and row["ts"] >= now - PERCEPTION_WINDOW:
                active[key] = (row["ts"], "inspect" if medium == "image" else "listen")
            elif row.get("status") == "finished":
                active.pop(key, None)
            continue
        if row["ts"] < now - STATE_WINDOW:
            continue
        kind = _event(row)
        if kind in _STATE_ENDS:
            state = None
        elif kind in _STATE_SIGNALS:
            state = _STATE_SIGNALS[kind]
    return max(active.values(), default=(0.0, state), key=lambda value: value[0])[1]


def day_summary(cfg, *, now=None):
    """Today in numbers only: how often she was called, what she did. No text, no ids (only a group count)."""
    now = time.time() if now is None else now
    counts, groups = {}, set()
    try:
        with open(Path(cfg.INTERACTION_LOG_DIR) / f"{day_key(now)}.jsonl", encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                kind = row.get("kind")
                if kind == "incoming":
                    counts["messages"] = counts.get("messages", 0) + 1
                    groups.add(row.get("group"))
                elif kind == "decision" and row.get("selected") is False:
                    counts["passed"] = counts.get("passed", 0) + 1
                elif kind == "natural_feedback":
                    counts["feedback"] = counts.get("feedback", 0) + 1
                signal = _event(row)
                if signal:
                    counts[signal] = counts.get(signal, 0) + 1
    except OSError:
        pass
    return {"day": day_key(now), "groups": len(groups - {None}), **counts}


def render_day_summary(summary):
    """The numbers as one plain Chinese paragraph for her to talk from."""
    n = summary.get
    if not n("messages"):
        return f"今天（{n('day')}）本机还没有收到群消息记录。"
    called = sum(n(k, 0) for k in ("mention", "named", "quoted", "called"))
    parts = [f"{n('groups')} 个群一共收到 {n('messages')} 条消息"]
    if called:
        how = "、".join(f"{label} {n(k)}" for k, label in (("mention", "@"), ("named", "喊名字"), ("quoted", "引用"))
                       if n(k))
        parts.append(f"被叫到 {called} 次" + (f"（{how}）" if how else ""))
    for key, words in (("said", "回了 {} 句"), ("chimed", "没人叫也插了 {} 句"), ("proactive", "主动开了 {} 次话头"),
                       ("drew", "画了 {} 张图"), ("voice", "发了 {} 条语音"), ("searching", "转后台查资料 {} 次"),
                       ("media_end", "有 {} 次图或语音没发成"), ("passed", "判断后没接的有 {} 次"),
                       ("feedback", "群友对她的回应有反应 {} 次")):
        if n(key):
            parts.append(words.format(n(key)))
    return f"今天（{n('day')}）：" + "，".join(parts) + "。"


def snapshot(cfg, *, since=None, now=None, cues=()):
    """The whole presence payload. `since` filters events the pet has already seen."""
    now = time.time() if now is None else now
    since = now - 60 if since is None or not math.isfinite(since) else max(since, now - EVENT_WINDOW)
    bot, gateway = _bot(cfg, now)
    mood = _mood(cfg, now)
    _, circadian = activation.circadian(datetime.fromtimestamp(now).hour)
    events, chatter = _activity(cfg, now, since) if bot == "ready" else ([], 0)
    events += [dict(cue) for cue in cues if cue.get("ts", 0) > since]
    # state 是每次心跳都带的「现在」，不受 since 去重影响；状态一停就自然消失。
    state = _recent_state(cfg, now) if bot == "ready" else None
    return {"bot": bot, "gateway_connected": gateway, "mood": round(mood, 3),
            "circadian": circadian, "chatter": chatter, "state": state,
            "events": events, "now": round(now, 3)}
