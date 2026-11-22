"""Deterministic parser for one M7A run."""

import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime

from starrail_auto.reporting.models import RunReport, StaminaRun
from starrail_auto.reporting.training_plan import TrainingGoal

LOG_LINE_PATTERN = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})"
    r" \| (?P<level>INFO|WARNING|ERROR|CRITICAL) \| (?P<message>.*)$"
)
SECTION_PATTERN = re.compile(r"^\|\s*(?P<label>[^|]+?)\s*\|$")
SEPARATOR_LABEL_PATTERN = re.compile(r"^-{3,}\s*(?P<label>[^-].*?)\s*-{3,}$")
DAILY_TASK_PENDING_PATTERN = re.compile(r"^(?P<task>.+?): 待完成(?:\s+\+.*)?$")
DAILY_COMPLETED_PATTERN = re.compile(
    r"^完成任务: (?P<task>.+?) \(\+\d+分\)，当前分数: (?P<score>\d+/\d+)$"
)
DAILY_BLOCKED_PATTERN = re.compile(r"^任务无法完成: (?P<task>.+)$")
DAILY_SCORE_PATTERN = re.compile(
    r"(?:当前(?:累计)?分数[：:]|^每日实训活跃度)\s*(?P<score>\d+\s*/\s*\d+)"
)
# M7A v2026.11.19 起体力计划换了写法：每项一行开头，每批一行“已结算 N 次”，
# 资源不足时一行说当前计划还剩几次；下一项开头即上一项已打满。
PLAN_START_PATTERN = re.compile(
    r"^体力计划 \[\d+/\d+\] (?P<type>.+?) · (?P<name>.+?)，剩余 (?P<count>\d+) 次$"
)
SETTLED_PATTERN = re.compile(r"^已结算 (?P<count>\d+) 次$")
SHORTAGE_PATTERN = re.compile(r"^(?P<shortage>.+?不足)，结束本副本项$")
PLAN_KEPT_PATTERN = re.compile(r"^资源不足，保留当前计划的 (?P<count>\d+) 次及后续计划$")
PLANS_DONE_MARKER = "体力计划已完成"
TARGET_INSTANCE_PATTERN = re.compile(r"^使用培养目标副本：(?P<type>.+?) · (?P<name>.+)$")
CLAIMED_REWARD_PATTERN = re.compile(r"^已领取(?P<reward>.+?)奖励$")
# 领奖各步骤出错时 M7A v2026.11.19 打 ERROR“邮件失败：原因”（tasks/base/task_steps.py 的 run_steps），
# v2026.11.20 起改打 WARNING“邮件奖励待核对：原因”（同文件的 optional_reward）。
REWARD_FAILED_PATTERN = re.compile(
    r"^(?P<reward>委托|邮件|支援礼盒|无名勋礼|短信|成就)(?:失败：.*|未完成|奖励待核对：.*)$"
)
# 体力计划各行的冒号全角、半角都认：M7A v2026.9.30 起把“计划次数”“剩余次数”后的
# 冒号改成了全角，旧规则从 10-04 起漏掉了所有刷副本记录。
PLAN_PATTERN = re.compile(
    r"^执行体力计划 \[\d+/\d+\][:：]\s*(?P<name>.+), 计划次数[:：]\s*(?P<count>\d+)$"
)
FARM_PATTERN = re.compile(
    r"开始刷(?P<name>.+?)，总计(?P<rounds>\d+)轮，每轮包含(?P<rewards>\d+)次"
)
INSTANCE_COMPLETED_PATTERN = re.compile(r"^第(?P<count>\d+)次副本完成$")
PLAN_REMAINING_PATTERN = re.compile(
    r"^体力计划剩余[:：]\s*(?P<name>.+), 剩余次数[:：]\s*(?P<count>\d+)$"
)
PLAN_COMPLETED_PATTERN = re.compile(r"^体力计划已完成[:：]\s*(?P<name>.+)$")
PLAN_SKIPPED_PATTERN = re.compile(r"^无法执行[:：]\s*(?P<name>.+?)，(?P<reason>.+)$")
PLAN_ERROR_PATTERN = re.compile(r"^执行体力计划时出错[:：]\s*(?P<reason>.+)$")
TRAINING_TARGET_PATTERN = re.compile(r"^培养目标(?P<character>.+?)的待刷副本:$")
DIRECT_REWARD_PATTERN = re.compile(r"^领取(?P<reward>.+?)奖励完成$")
ACTIVITY_REMAINING_PATTERN = re.compile(
    r"^(?P<activity>位面分裂|异器盈界|花藏繁生)剩余次数[：:]"
    r"(?P<count>\d+)$"
)
REDEMPTION_RESULT_PATTERN = re.compile(
    r"^兑换码使用(?P<status>成功|失败): .+ \((?P<index>\d+)/(?P<total>\d+)\)$"
)
REDEMPTION_SUMMARY_PATTERN = re.compile(r"^成功使用了(?P<count>\d+)个兑换码:$")
# M7A v2026.11.19 起写“剩余奖励次数”；“启用历战余响”这一步先打这一行再开打，不另起标题。
ECHO_OF_WAR_PATTERN = re.compile(
    r"^历战余响本周(?:可领取|剩余)奖励次数[：:](?P<remaining>\d+)/(?P<total>\d+)$"
)
ECHO_FAILED_PREFIX = "历战余响失败："
DIVERGENT_SCORE_PATTERN = re.compile(
    r"^差分宇宙积分[：:]\s*(?P<score>\d+)\s*/\s*(?P<total>\d+)$"
)
DIVERGENT_DURATION_PATTERN = re.compile(
    r"^本次差分宇宙用时[：:](?P<minutes>\d+) 分钟 (?P<seconds>\d+) 秒$"
)
DIVERGENT_COUNTS_PATTERN = re.compile(
    r"^已记录差分宇宙次数[：:]今日 (?P<daily>\d+) 次，本周 (?P<weekly>\d+) 次$"
)
REDEMPTION_CODE_ONLY_PATTERN = re.compile(r"^[A-Za-z0-9]{8,24}$")
PLAN_CONSTRAINT_PATTERN = re.compile(r"^开拓力 < \d+$|^开拓力: \d+ = 0 次挑战$")

DAILY_COMPLETED_MARKER = "每日实训已完成"
DAILY_ALREADY_SETTLED_MARKER = "每日实训尚未刷新"
DAILY_INCOMPLETE_MARKER = "每日实训未完成"
RUN_STOP_MARKER = "停止运行"
STALE_SECONDS = 600
REPEATED_FAILURE_THRESHOLD = 3

KNOWN_STALL_MESSAGES = (
    "未识别出任何界面",
    "当前界面：未知",
    "截图失败：没有找到游戏窗口",
)
# ERROR 级别里的排障提示、重复包装和已另行汇总的兑换码结果，不算独立错误。
NON_FAILURE_ERROR_PREFIXES = (
    "请关闭",
    "你可以通过",
    "当前界面：",
    "执行体力计划时出错",
    "兑换码使用",
)


def _append_unique(items: list[str], value: str) -> None:
    value = value.strip()
    if value and value not in items:
        items.append(value)


def _replace_prefixed(items: list[str], prefix: str, value: str) -> None:
    """Keep only the latest snapshot and place it at its actual event position."""
    for index, item in enumerate(items):
        if item.startswith(prefix):
            items.pop(index)
            break
    items.append(value)


def _in_power_plan_section(active_section: str) -> bool:
    return active_section == "执行体力计划" or active_section.startswith("体力计划：")


def _redact_sensitive_message(message: str) -> str:
    return re.sub(
        r"^(兑换码使用(?:成功|失败):)\s+.+?(\s+\(\d+/\d+\))$",
        r"\1 [已隐藏]\2",
        message,
    )


def _normalized_task_name(value: str) -> str:
    return re.sub(r"[\s·\-—_]", "", value).casefold()


def _plan_remaining_for(
    task_name: str,
    power_plan_remaining: dict[str, int],
) -> int | None:
    target = _normalized_task_name(task_name)
    return next(
        (
            count
            for name, count in power_plan_remaining.items()
            if _normalized_task_name(name) == target
        ),
        None,
    )


def _trainee(task_name: str, goals: Sequence[TrainingGoal]) -> str:
    normalized_task = _normalized_task_name(task_name)
    for goal in goals:
        dungeon = _normalized_task_name(goal.dungeon)
        if goal.dungeon and goal.dungeon != "待填写" and dungeon in normalized_task:
            return f"{goal.character} {goal.category}"
    return ""


def _meaningful_message(message: str) -> bool:
    ignored = (
        "当前界面：",
        "切换到：",
        "准备发送 winotify",
        "winotify 通知发送完成",
        "GitHub 确认",
        # M7A 出错后固定附带的截图与排障套话，不是卡住的地方。
        "错误截图已保存",
        "反馈问题时请附上此截图",
        "请关闭",
        "你可以通过",
    )
    return not message.startswith(ignored)


def _record_error(report: RunReport, message: str) -> None:
    if message.startswith(NON_FAILURE_ERROR_PREFIXES):
        return
    _append_unique(report.errors, message.removeprefix("发生错误").strip())


def _detect_repeated_stall(
    recent_events: list[tuple[datetime, str, str]],
) -> tuple[str, int] | None:
    tail = recent_events[-30:]
    matched: list[str] = []
    for _timestamp, level, message in tail:
        if level not in {"WARNING", "ERROR", "CRITICAL"}:
            continue
        for marker in KNOWN_STALL_MESSAGES:
            if marker in message:
                matched.append(marker)
                break
        else:
            if "切换到" in message and "超时" in message:
                matched.append(re.sub(r"\s+", " ", message))

    if not matched:
        return None
    marker, count = Counter(matched).most_common(1)[0]
    if count < REPEATED_FAILURE_THRESHOLD:
        return None
    if not any(marker in event[2] for event in tail[-5:]):
        return None
    return marker, count


def _latest_run(report: RunReport, name: str) -> StaminaRun | None:
    return next((item for item in reversed(report.stamina_runs) if item.name == name), None)


def _finish_plan(run: StaminaRun | None) -> None:
    """新写法里一项计划打满就结束，不再单独报“计划已完成”。"""
    if run is not None and run.status == "started":
        run.status = "completed"
        run.remaining_plan_count = 0


def _next_plan(name: str, power_plan_remaining: dict[str, int]) -> str:
    """运行后的体力计划里排在 ``name`` 后面的那一项；M7A 新写法不再逐项报保留的计划。"""
    names = list(power_plan_remaining)
    target = _normalized_task_name(name)
    for index, candidate in enumerate(names[:-1]):
        if _normalized_task_name(candidate) == target:
            return names[index + 1]
    return ""


def parse_m7a_run(
    content: str,
    *,
    now: datetime,
    training_goals: Sequence[TrainingGoal] = (),
    run_stage: str = "",
    force_failed: bool = False,
    power_plan_remaining: dict[str, int] | None = None,
    default_instance: str = "",
    echo_instance: str = "",
) -> RunReport:
    """Parse only the content after the run's recorded byte checkpoint.

    ``default_instance`` 是计划打完后清体力用的副本（“类型 - 名称”），新写法的日志里不写名字。
    ``echo_instance`` 是历战余响打的首领（“历战余响 - 名称”），日志里同样不写。
    """
    power_plan_remaining = power_plan_remaining or {}
    report = RunReport(run_stage=run_stage)
    events: list[tuple[datetime, str, str]] = []
    active_section = ""
    active_plan: StaminaRun | None = None
    active_activity: StaminaRun | None = None
    active_default_stamina: StaminaRun | None = None
    active_echo: StaminaRun | None = None
    pending_activity_name = ""
    pending_activity_remaining: int | None = None
    pending_activity_batch_count = 0
    pending_plan_batch_count = 0
    capturing_training_dungeons = False
    detected_training_target = ""
    detected_training_dungeons: list[str] = []
    last_plan_constraint = ""
    last_shortage = ""
    last_screen = ""
    redemption_total = 0
    redemption_failed = 0
    capturing_redemption_codes = False
    divergent_duration = ""
    divergent_daily_count: int | None = None
    divergent_weekly_count: int | None = None

    def start_stamina_run(run: StaminaRun) -> StaminaRun:
        run.trainee = _trainee(run.name, training_goals)
        report.stamina_runs.append(run)
        return run

    for raw_line in content.splitlines():
        line = raw_line.strip()
        section_match = SECTION_PATTERN.match(line)
        if section_match:
            label = section_match.group("label").strip()
            if label.startswith("开始") and label not in {"开始运行", "开始检测更新"}:
                active_section = label.removeprefix("开始").strip()
                active_echo = None
                if active_section != "执行体力计划":
                    active_plan = None
                    pending_plan_batch_count = 0
                if active_section != "检测活动":
                    active_activity = None
                    pending_activity_batch_count = 0
                if active_section != "清体力":
                    active_default_stamina = None
                if active_section == "清体力":
                    pending_activity_name = ""
                    pending_activity_remaining = None
            elif label == RUN_STOP_MARKER:
                report.stopped_normally = True
                active_section = ""
            continue

        separator_match = SEPARATOR_LABEL_PATTERN.match(line)
        if separator_match:
            farm_match = FARM_PATTERN.search(separator_match.group("label").strip())
            if not farm_match:
                continue
            farm_name = farm_match.group("name").strip()
            farm_rounds = int(farm_match.group("rounds"))
            farm_rewards = int(farm_match.group("rewards"))
            if _in_power_plan_section(active_section) and active_plan is not None:
                active_plan.name = farm_name
                if active_plan.rounds is None:
                    active_plan.rounds = farm_rounds
                    active_plan.rewards_per_round = farm_rewards
                else:
                    active_plan.rounds += farm_rounds
                    if active_plan.rewards_per_round != farm_rewards:
                        active_plan.rewards_per_round = None
                pending_plan_batch_count = farm_rounds * farm_rewards
            elif pending_activity_name and pending_activity_remaining is not None:
                if active_activity is None or active_activity.name != farm_name:
                    active_activity = start_stamina_run(
                        StaminaRun(
                            name=farm_name,
                            source="activity",
                            activity_name=pending_activity_name,
                            activity_start_remaining=pending_activity_remaining,
                            activity_remaining_count=pending_activity_remaining,
                            remaining_plan_count=_plan_remaining_for(
                                farm_name, power_plan_remaining
                            ),
                        )
                    )
                pending_activity_batch_count = farm_rounds * farm_rewards
            elif active_section == "清体力":
                active_default_stamina = start_stamina_run(
                    StaminaRun(
                        name=farm_name,
                        source="default",
                        rounds=farm_rounds,
                        rewards_per_round=farm_rewards,
                    )
                )
            continue

        log_match = LOG_LINE_PATTERN.match(line)
        if not log_match:
            continue

        timestamp = datetime.strptime(
            log_match.group("timestamp"),
            "%Y-%m-%d %H:%M:%S,%f",
        )
        level = log_match.group("level")
        message = _redact_sensitive_message(log_match.group("message").strip())
        if capturing_redemption_codes:
            if REDEMPTION_CODE_ONLY_PATTERN.match(message):
                continue
            capturing_redemption_codes = False
        events.append((timestamp, level, message))
        report.last_log_at = timestamp

        reward_match = DIRECT_REWARD_PATTERN.match(message)
        if reward_match:
            _append_unique(report.rewards, reward_match.group("reward"))
        claimed_match = CLAIMED_REWARD_PATTERN.match(message)
        if claimed_match and claimed_match.group("reward") != "实训档位":
            # 实训档位奖励由“每日实训已完成”记成“每日实训”。
            _append_unique(report.rewards, claimed_match.group("reward"))
        reward_failed_match = REWARD_FAILED_PATTERN.match(message)
        if reward_failed_match and level in {"ERROR", "WARNING"} and active_section == "领取奖励":
            _append_unique(report.unclaimed_rewards, reward_failed_match.group("reward"))
        if message == "邮件奖励已领取":
            _append_unique(report.rewards, "邮件")
        if message == "模拟宇宙奖励已领取":
            _append_unique(report.rewards, "模拟宇宙")

        redemption_result = REDEMPTION_RESULT_PATTERN.match(message)
        if redemption_result:
            redemption_total = max(
                redemption_total,
                int(redemption_result.group("total")),
            )
            if redemption_result.group("status") == "失败":
                redemption_failed += 1

        redemption_summary = REDEMPTION_SUMMARY_PATTERN.match(message)
        if redemption_summary:
            success_count = int(redemption_summary.group("count"))
            failed_count = max(redemption_failed, redemption_total - success_count)
            text = f"兑换码：成功{success_count}个"
            if failed_count:
                text += f"，失败{failed_count}个"
            _append_unique(report.other_tasks, text)
            capturing_redemption_codes = True

        echo_match = ECHO_OF_WAR_PATTERN.match(message)
        if echo_match:
            echo_remaining = int(echo_match.group("remaining"))
            if echo_remaining and not _in_power_plan_section(active_section):
                # 打的次数和体力写进「体力去向」，本周还剩几次奖励由那一行算出。
                active_echo = start_stamina_run(
                    StaminaRun(
                        name=echo_instance or "历战余响",
                        source="echo",
                        planned_count=echo_remaining,
                    )
                )
                active_section = "历战余响"
            else:
                _append_unique(
                    report.other_tasks,
                    f"历战余响：本周剩余奖励次数 {echo_remaining}/{echo_match.group('total')}",
                )
        if active_echo is not None and message.startswith(ECHO_FAILED_PREFIX):
            active_echo.status = "failed"
            active_echo.reason = message.removeprefix(ECHO_FAILED_PREFIX)

        duration_match = DIVERGENT_DURATION_PATTERN.match(message)
        if duration_match:
            divergent_duration = (
                f"{duration_match.group('minutes')}分{duration_match.group('seconds')}秒"
            )

        counts_match = DIVERGENT_COUNTS_PATTERN.match(message)
        if counts_match:
            divergent_daily_count = int(counts_match.group("daily"))
            divergent_weekly_count = int(counts_match.group("weekly"))

        if message == "差分宇宙已完成":
            details = ["完成1次"]
            if divergent_duration:
                details.append(f"用时{divergent_duration}")
            if divergent_daily_count is not None:
                details.append(f"今日{divergent_daily_count}次")
            if divergent_weekly_count is not None:
                details.append(f"本周{divergent_weekly_count}次")
            _append_unique(report.other_tasks, f"差分宇宙：{'，'.join(details)}")

        divergent_score_match = DIVERGENT_SCORE_PATTERN.match(message)
        if divergent_score_match:
            _replace_prefixed(
                report.other_tasks,
                "差分宇宙积分 ",
                "差分宇宙积分 "
                f"{divergent_score_match.group('score')}/{divergent_score_match.group('total')}",
            )

        activity_match = ACTIVITY_REMAINING_PATTERN.match(message)
        if activity_match:
            pending_activity_name = activity_match.group("activity")
            pending_activity_remaining = int(activity_match.group("count"))

        target_match = TRAINING_TARGET_PATTERN.match(message)
        if target_match:
            detected_training_target = target_match.group("character").strip()
            capturing_training_dungeons = True
        elif capturing_training_dungeons:
            if message.startswith("准备发送 winotify"):
                capturing_training_dungeons = False
            elif " - " in message and not message.startswith(("当前界面", "切换到")):
                _append_unique(detected_training_dungeons, message)

        if message.startswith("当前界面："):
            last_screen = message.removeprefix("当前界面：").strip()

        pending_match = DAILY_TASK_PENDING_PATTERN.match(message)
        if pending_match:
            _append_unique(report.daily_unfinished, pending_match.group("task"))

        completed_match = DAILY_COMPLETED_PATTERN.match(message)
        if completed_match:
            task = completed_match.group("task").strip()
            _append_unique(report.daily_completed_this_run, task)
            if task in report.daily_unfinished:
                report.daily_unfinished.remove(task)
            report.daily_score = completed_match.group("score")

        blocked_match = DAILY_BLOCKED_PATTERN.match(message)
        if blocked_match:
            _append_unique(report.daily_unfinished, blocked_match.group("task"))

        score_match = DAILY_SCORE_PATTERN.search(message)
        if score_match:
            report.daily_score = score_match.group("score").replace(" ", "")

        if message == DAILY_COMPLETED_MARKER:
            report.daily_status = "completed"
            report.overall_status = "completed"
            _append_unique(report.rewards, "每日实训")
        elif message == DAILY_ALREADY_SETTLED_MARKER:
            report.daily_status = "completed"
            report.overall_status = "completed"
            report.daily_already_settled = True
        elif message == DAILY_INCOMPLETE_MARKER:
            report.daily_status = "failed"
            report.overall_status = "failed"
        elif message == "开始「差分宇宙」":
            active_section = "差分宇宙"

        plan_match = PLAN_PATTERN.match(message)
        if plan_match:
            last_plan_constraint = ""
            active_activity = None
            pending_activity_batch_count = 0
            pending_plan_batch_count = 0
            active_plan = start_stamina_run(
                StaminaRun(
                    name=plan_match.group("name").strip(),
                    planned_count=int(plan_match.group("count")),
                )
            )
            active_section = f"体力计划：{active_plan.name}"

        new_plan_match = PLAN_START_PATTERN.match(message)
        if new_plan_match:
            _finish_plan(active_plan)
            last_shortage = ""
            active_plan = start_stamina_run(
                StaminaRun(
                    name=f"{new_plan_match.group('type')} - {new_plan_match.group('name')}",
                    planned_count=int(new_plan_match.group("count")),
                )
            )
            active_section = f"体力计划：{active_plan.name}"

        target_instance_match = TARGET_INSTANCE_PATTERN.match(message)
        if target_instance_match:
            default_instance = (
                f"{target_instance_match.group('type')} - {target_instance_match.group('name')}"
            )

        shortage_match = SHORTAGE_PATTERN.match(message)
        if shortage_match:
            last_shortage = shortage_match.group("shortage")
            if active_echo is not None and active_echo.status == "started":
                if active_echo.completed_instances:
                    active_echo.status = "completed"
                else:
                    active_echo.status = "skipped"
                    active_echo.reason = last_shortage

        settled_match = SETTLED_PATTERN.match(message)
        if settled_match:
            settled = int(settled_match.group("count"))
            if active_plan is not None and _in_power_plan_section(active_section):
                active_plan.completed_instances += settled
                if (
                    active_plan.planned_count is not None
                    and active_plan.completed_instances >= active_plan.planned_count
                ):
                    _finish_plan(active_plan)
            elif active_echo is not None:
                active_echo.completed_instances += settled
                if active_echo.completed_instances >= (active_echo.planned_count or 0):
                    active_echo.status = "completed"
            elif active_section == "清体力":
                if active_default_stamina is None:
                    active_default_stamina = start_stamina_run(
                        StaminaRun(
                            name=default_instance or "默认副本",
                            source="default",
                            status="completed",
                        )
                    )
                active_default_stamina.completed_instances += settled

        if message == PLANS_DONE_MARKER:
            _finish_plan(active_plan)
            active_plan = None
            active_section = "清体力"

        kept_match = PLAN_KEPT_PATTERN.match(message)
        if kept_match and active_plan is not None:
            kept_reason = f"{last_shortage or '资源不足'}，保留该计划"
            active_plan.remaining_plan_count = int(kept_match.group("count"))
            if active_plan.completed_instances:
                active_plan.status = "completed"
            else:
                active_plan.status = "skipped"
                active_plan.reason = kept_reason
            next_name = _next_plan(active_plan.name, power_plan_remaining)
            if next_name:
                start_stamina_run(StaminaRun(name=next_name, status="skipped", reason=kept_reason))

        completed_instance_match = INSTANCE_COMPLETED_PATTERN.match(message)
        if (
            completed_instance_match
            and active_plan is not None
            and pending_plan_batch_count == 0
        ):
            active_plan.completed_instances = max(
                active_plan.completed_instances,
                int(completed_instance_match.group("count")),
            )

        if message == "副本任务完成":
            if _in_power_plan_section(active_section) and active_plan is not None:
                if pending_plan_batch_count > 0:
                    active_plan.completed_instances += pending_plan_batch_count
                    pending_plan_batch_count = 0
                active_plan.status = "completed"
            elif active_activity is not None and pending_activity_batch_count > 0:
                active_activity.completed_instances += pending_activity_batch_count
                active_activity.activity_remaining_count = max(
                    0,
                    (active_activity.activity_start_remaining or 0)
                    - active_activity.completed_instances,
                )
                active_activity.status = "completed"
                pending_activity_batch_count = 0
            elif active_section == "清体力" and active_default_stamina is not None:
                active_default_stamina.status = "completed"
                active_default_stamina = None

        if active_plan is not None and (
            PLAN_CONSTRAINT_PATTERN.match(message)
            or message.startswith("沉浸器数量识别失败")
        ):
            last_plan_constraint = message

        remaining_match = PLAN_REMAINING_PATTERN.match(message)
        if remaining_match:
            matching = _latest_run(report, remaining_match.group("name").strip())
            if matching:
                matching.remaining_plan_count = int(remaining_match.group("count"))
                matching.status = "completed"

        plan_completed_match = PLAN_COMPLETED_PATTERN.match(message)
        if plan_completed_match:
            matching = _latest_run(report, plan_completed_match.group("name").strip())
            if matching:
                matching.remaining_plan_count = 0
                matching.status = "completed"

        skipped_match = PLAN_SKIPPED_PATTERN.match(message)
        if skipped_match:
            name = skipped_match.group("name").strip()
            stated_reason = skipped_match.group("reason").strip()
            matching = _latest_run(report, name)
            if matching:
                matching.status = "skipped"
                matching.reason = (
                    f"{last_plan_constraint}，{stated_reason}"
                    if last_plan_constraint
                    else stated_reason
                )
            else:
                _append_unique(report.other_tasks, f"{name}未执行：{stated_reason}")

        plan_error_match = PLAN_ERROR_PATTERN.match(message)
        if plan_error_match and active_plan is not None:
            active_plan.status = "failed"
            active_plan.reason = plan_error_match.group("reason").strip()

        if level in {"ERROR", "CRITICAL"}:
            _record_error(report, message)

    for stamina_run in report.stamina_runs:
        if (
            not stamina_run.trainee
            and detected_training_target
            and any(
                stamina_run.name.casefold() == dungeon.casefold()
                for dungeon in detected_training_dungeons
            )
        ):
            stamina_run.trainee = detected_training_target

    if force_failed:
        report.overall_status = "failed"
        if report.daily_status == "unknown":
            report.daily_status = "failed"

    if report.stopped_normally:
        if report.overall_status == "unknown":
            report.overall_status = "failed"
        return report

    meaningful = [event for event in events if _meaningful_message(event[2])]
    last_message = meaningful[-1][2] if meaningful else ""
    if active_section == "差分宇宙" and last_message:
        report.current_task = f"差分宇宙：{last_message}"
    elif not active_section and last_screen and "无法切换到" in last_message:
        # 切不动界面时，M7A 最后认出的画面就是卡住的地方。
        report.current_task = f"游戏画面：{last_screen}"
    else:
        report.current_task = active_section or last_message or run_stage or "未知阶段"

    comparable_now = now.replace(tzinfo=None) if now.tzinfo else now
    stale_seconds = (
        max(0, int((comparable_now - report.last_log_at).total_seconds()))
        if report.last_log_at
        else 0
    )
    repeated_stall = _detect_repeated_stall(events)

    if force_failed:
        report.current_reason = run_stage or last_message or "主链路返回失败"
    elif stale_seconds >= STALE_SECONDS:
        report.overall_status = "stalled"
        report.current_reason = (
            f"日志已{stale_seconds // 60}分钟无进展；"
            f"最后记录：{last_message or '无有效进度'}"
        )
    elif repeated_stall:
        marker, count = repeated_stall
        report.overall_status = "stalled"
        report.current_reason = f"近期重复{count}次“{marker}”"
    else:
        if report.overall_status == "unknown":
            report.overall_status = "in_progress"
        report.current_reason = f"日志仍在更新；最后记录：{last_message}" if last_message else "等待新日志"

    return report
