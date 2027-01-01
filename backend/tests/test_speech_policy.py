"""告警与语音的契约测试：**正确的操作不许出声，做错的地方必须看得见、听得懂**。

背景：v2.3 曾把语音整体移除，只保留「短提示音 + 屏幕告警条」；重新加入语音后，
下面这些约束一条都不能丢：
  1. 朗读只允许出现在 `lib/voice.ts` 一处 —— 页面/组件直接摸 speechSynthesis，
     迟早会出现「这里念了、那里没念」「关不掉的语音」；
  2. 只有 fail / danger 出声；pass / warn / unknown 静音；
  3. 一帧只响一次，且 danger 优先于 fail（哪怕 fail 排在前面）；
  4. 提示音必须用 Web Audio 合成，且必须在用户手势里 prime（否则静音无报错）；
  5. 出声与上屏分离：关掉告警音/语音播报后，文字原因仍然要显示；
  6. 录像必须带麦克风音轨（教师复盘要听现场声音），麦克风被拒才降级为无声。

这些回归在浏览器里几乎测不出来（得真人盯着屏幕听），所以用源码级断言守住。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "frontend" / "src"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _speech_ts() -> str:
    return _read(FE / "lib" / "speech.ts")


def _alarm_ts() -> str:
    return _read(FE / "lib" / "alarm.ts")


def _voice_ts() -> str:
    return _read(FE / "lib" / "voice.ts")


def _fn_body(src: str, signature: str) -> str:
    """截取一个 TS 函数体（到第一个顶格的 `}` 为止）。

    这些函数都很短，且缩进一致，这样比引入 JS 运行时（node/ts-node）更省事，
    也避免测试依赖 Node 环境。
    """
    seg = src.split(signature, 1)
    assert len(seg) == 2, f"找不到 {signature}"
    return seg[1].split("\n}", 1)[0]


# ---------------------------------------------------------------- 语音只能有一处
def test_speech_synthesis_is_isolated_in_voice_module():
    """除 lib/voice.ts 外，任何文件都不许直接调浏览器语音合成。

    集中到一处才能保证：开关、去重、打断策略只有一份实现，
    否则「学生页关了语音播报，教师页还在念」这类问题迟早出现。
    """
    bad = []
    for p in list(FE.rglob("*.ts")) + list(FE.rglob("*.tsx")):
        if p.name == "voice.ts":
            continue
        s = _read(p)
        if "speechSynthesis" in s or "SpeechSynthesisUtterance" in s:
            bad.append(str(p.relative_to(FE)))
    assert not bad, "语音合成只能在 lib/voice.ts 里调用: " + ", ".join(bad)


def test_voice_module_has_toggle_and_throttle():
    """朗读必须受开关控制，且告警连发时不能排成长队。"""
    src = _voice_ts()
    assert "speechSynthesis" in src, "朗读应由 lib/voice.ts 统一封装"
    assert "setVoiceEnabled" in src and "if (!enabled) return false" in src
    assert "ALERT_GAP_MS" in src, "告警朗读需要最小间隔，避免一句话反复念"
    assert "ALERT_DEDUPE_MS" in src, "同一句告警需要去重窗口"
    assert "cancel()" in src, "新告警必须打断上一条（危险优先）"


def test_alarm_module_uses_web_audio_not_audio_files():
    """提示音必须现场合成：不引入音频文件，打包就不必担心资源丢失。"""
    src = _alarm_ts()
    assert "createOscillator" in src, "提示音应由 Web Audio 合成"
    # 模块注释里会提到「为什么不用 <audio src=beep.mp3>」，所以只看真实代码行（跳过注释）
    code = "\n".join(
        line for line in src.splitlines() if not line.strip().startswith(("*", "//", "/*"))
    )
    assert "<audio" not in code and ".mp3" not in code and ".wav" not in code, \
        "不允许依赖音频文件（打包体积/路径/实例上限都是坑）"


def test_alarm_and_voice_are_primed_inside_user_gesture():
    """必须点击时 resume AudioContext / 唤醒语音引擎，否则首次无声且不报错。

    这是踩过的坑：浏览器 autoplay 策略会把首次创建的 AudioContext 留在
    `suspended`，`play()` 不抛异常也不出声。
    """
    src = _read(FE / "features" / "student" / "console" / "useEdgeCapture.ts")
    # 采集权限可切换后，开流逻辑在 openStream 里；它由点击路径上的 startCapture
    # 直接调用（中间不能先 await 别的东西），否则 prime 会脱离用户手势栈。
    seg = src.split("const openStream", 1)
    assert len(seg) == 2, "找不到 openStream"
    body = seg[1].split("\n  const ", 1)[0]
    assert "primeAlarm()" in body, "开流（用户点击）里必须 primeAlarm()"
    assert "primeVoice()" in body, "朗读也必须在用户手势里唤醒，否则首次静默"
    click = src.split("const startCapture", 1)
    assert len(click) == 2, "找不到 startCapture"
    assert "openStream(true)" in click[1].split("\n  const ", 1)[0], \
        "startCapture 必须在点击栈里直接开流"


def test_alarm_has_throttle_and_fade():
    """节流防连珠炮，淡入淡出防爆音。两条都不能删。"""
    src = _alarm_ts()
    assert "THROTTLE_MS" in src
    assert "linearRampToValueAtTime" in src, "直接开关 gain 会听到「啪」的爆音"


# ---------------------------------------------------------------- 策略判定
def test_policy_module_documents_silence_rule():
    """策略模块必须把「pass 不响」写在注释里，防止后人改回去。"""
    src = _speech_ts()
    assert "pass" in src and ("不响" in src or "静音" in src or "不出声" in src)
    assert "export function verdictNeedsAlarm" in src
    assert "export function pickAlarmVerdict" in src


def test_verdict_needs_alarm_only_fail_and_danger():
    """pass / warn / unknown 一律 false —— 必须显式枚举，不能只判真值。"""
    body = _fn_body(_speech_ts(), "export function verdictNeedsAlarm")
    assert "'fail'" in body and "'danger'" in body, "必须显式列出要响的两种判定"
    assert "'pass'" not in body and "'warn'" not in body, \
        "pass/warn 不应进入响铃白名单"


def test_alarm_for_prioritises_danger():
    """danger 优先：宁可最刺耳，也不能把危险降级成普通失败。"""
    body = _fn_body(_speech_ts(), "export function alarmFor")
    # danger 的判断必须出现在 fail 之前
    assert body.index("'danger'") < body.index("'fail'")
    assert "return null" in body


def test_pick_alarm_verdict_is_two_pass():
    """一帧多判定时：先扫 danger，再扫 fail，全 pass → null（静音）。

    两遍扫描不能合并成一遍 —— 否则「fail 排在 danger 前面」时会响错音。
    """
    body = _fn_body(_speech_ts(), "export function pickAlarmVerdict")
    assert body.count("for (const v of verdicts)") == 2, "必须是两遍扫描（danger 优先）"
    assert "return null" in body


# ---------------------------------------------------------------- 排队 vs 真失败
def test_busy_is_silent_only_when_real_failure():
    """排队中（只是没轮到）不许出声，只有真超时/真错误才提醒。

    忙碌回包高频重复，出声等于每秒催一遍；40 人同班时全班一起被吵，
    比不出声更糟。
    """
    body = _fn_body(_speech_ts(), "export function busyNeedsAlarm")
    assert "timeout" in body and "error" in body, "必须显式列出真失败原因"
    assert "queue" not in body, "queue/inflight 不应命中响铃"


def test_student_page_gates_sound_separately_from_text():
    """「上屏」与「出声」必须分离：关掉告警音/语音播报后文字原因仍要显示。"""
    src = _read(FE / "features" / "student" / "console" / "useClassAlerts.ts")
    seg = src.split("const say = useCallback", 1)
    assert len(seg) == 2, "找不到 say()"
    body = seg[1].split("\n  }, [])", 1)[0]
    # 上屏：setTongues 必须在 playAlarm/speakAlert 之前，且不受开关控制
    assert "setTongues" in body
    assert body.index("setTongues") < body.index("playAlarm"), "先上屏再出声"
    assert "alarmOn" not in body, "上屏不能被告警音开关拦住"
    assert "voiceOn" not in body, "上屏不能被告警语音开关拦住"
    assert "speakAlert" in body, "失败/危险时除了提示音还要念出原因"


def test_backend_sends_busy_reason():
    """后端必须把原因捎回去，否则前端过滤逻辑永远拿不到数据（死代码）。"""
    src = _read(ROOT / "backend" / "server" / "infer_queue.py")
    seg = src.split('"busy": busy,', 1)
    assert len(seg) == 2, "找不到 busy 回包"
    assert '"reason"' in seg[1][:200], "busy 回包必须带 reason 字段"


# ---------------------------------------------------------------- 告警必须可见
def test_student_page_shows_alert_reason_on_screen():
    """学生页必须有醒目的告警条，写明查验点名 + 原因。"""
    views = _read(FE / "features" / "student" / "console" / "ConsoleViews.tsx")
    console = _read(FE / "features" / "student" / "console" / "ClassConsole.tsx")
    assert "AlertBanner" in console, "控制台没有渲染告警条"
    assert "currentAlert" in console, "缺少当前告警状态"
    assert 'role="alert"' in views, "告警条需要 role=alert（读屏可播报）"
    assert "alert.point" in views, "必须显示是哪个查验点"


def test_teacher_board_shows_student_name_and_reason():
    """教师端必须显示「学生姓名 + 告警原因」，不能只有一个红点。"""
    src = _read(FE / "features" / "session" / "Board.tsx")
    parts = _read(FE / "features" / "session" / "board" / "parts.tsx")

    # 1. 有从事件流提取「每生最新告警」的函数
    assert "function latestAlerts" in parts, "缺少按学生归并最新告警的逻辑"

    # 2. 归并时必须跳过 info（否则卡片上一直挂着「查验通过」）
    body = parts.split("function latestAlerts", 1)[1].split("\n}", 1)[0]
    assert "severity === 'info'" in body and "continue" in body, "info 事件不应算告警"

    # 3. 卡片接收 alert 并在顶部渲染
    card = parts.split("StudentCard", 1)
    assert len(card) == 2, "找不到 StudentCard"
    assert "alert: StudentAlert | null" in card[1], "StudentCard 必须接收 alert 参数"
    assert "id={`stu-${student.student_id}`}" in card[1], "卡片需要锚点，供汇总栏跳转"

    # 4. 告警条里必须同时有查验点名与原因
    strip = card[1].split('role="alert"', 1)
    assert len(strip) == 2, "卡片内缺少告警条"
    assert "alert.checkpoint" in strip[1][:1200], "告警条要显示查验点名"
    assert "alert.reason" in strip[1][:1200], "告警条要显示具体原因"

    # 5. 顶部汇总：人数 + 可点击姓名（学生多时卡片会滚出屏幕）
    assert "人需要关注" in src, "缺少顶部告警汇总"
    assert "scrollIntoView" in src, "汇总里的姓名应可跳转到对应卡片"


def test_teacher_has_no_voice_only_action_left():
    """教师端不应残留「仅语音播报」这类已失效的操作。

    只扫 JSX 文案（引号里的中文），注释里解释「为什么去掉语音」是允许的。
    """
    src = _read(FE / "features" / "session" / "Board.tsx")
    assert "仅语音播报" not in src
    jsx_text = "\n".join(re.findall(r"[>「'\"`]([^<>'\"`]*[\u4e00-\u9fff][^<>'\"`]*)[<「'\"`]", src))
    assert "语音" not in jsx_text, "教师端界面文案不应再出现「语音」（功能已移除）"


# ---------------------------------------------------------------- 录像必须带声音
def test_recording_requests_microphone_track():
    """学生开了麦克风就必须把音轨录进去：回放录像没有声音，复盘价值会大打折扣。

    采集权限改为学生自主选择后，只有「自己关掉麦克风」这一种情况可以不请求音频；
    选了开麦就一定要请求音轨，系统层面被拒才降级为纯视频。
    """
    src = _read(FE / "lib" / "capture.ts")
    assert "audio: prefs.audio ? audio : false" in src, "开麦时必须请求麦克风，关掉时不请求"
    assert "audio: false" in src, "只允许在麦克风被拒时降级为纯视频"
    assert "video/webm;codecs=vp9,opus" in src, "带音轨时必须声明 opus，否则回放没声音"
    assert "audioBitsPerSecond" in src
    # 纯音频录制（学生关了摄像头）要能选中音频 mime，否则 MediaRecorder 直接报不支持
    assert "audio/webm;codecs=opus" in src, "无视频轨时必须用音频 mime"


def test_backend_brief_declares_voice_capability():
    """brief 必须告诉前端「语音走服务端还是浏览器、是否启用」，否则前端只能瞎猜。"""
    src = _read(ROOT / "backend" / "server" / "api" / "student.py")
    assert '"voice": voice,' in src, "brief 必须下发 voice 能力声明"
    assert '"tts_model": _audio_model("tts") if voice["tts"] == "server" else "",' in src
    assert 'def ask(sid: int):' in src, "缺少语音提问接口"
    assert '"/sessions/<int:sid>/ask"' in src
    assert '@bp.post("/tts")' in src, "缺少可选的服务端语音合成接口"


def test_audio_api_is_optional_and_configurable():
    """音频 API 必须是可选项：页面上能关、能只走浏览器、能接服务端。"""
    cfg = _read(ROOT / "backend" / "server" / "launcher" / "audioapi.py")
    assert "def asr_mode(" in cfg and "def tts_mode(" in cfg
    assert '"browser"' in cfg and '"off"' in cfg and '"none"' in cfg
    assert "audio_api.json" in cfg, "配置要落在数据目录，随目录搬迁"
    assert "def test_connection(" in cfg, "需要「测试连接」能力"
    # 模型名留空 = 浏览器能力，填了才走服务端
    assert "server\" if cfg.asr_model else \"browser\"" in cfg
    assert "server\" if cfg.tts_model else \"browser\"" in cfg

    sys_api = _read(ROOT / "backend" / "server" / "api" / "system.py")
    for path in ('"/audio-api"', '"/audio-api/test"'):
        assert path in sys_api, f"缺少管理接口 {path}"
