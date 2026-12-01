"""SoccerSim strategy entry point and primary match logic.

Structure, from high level to low level:
- main.py (this file): match strategy. ``play()`` dispatches through the Phase
  state machine to ``_act_*`` functions. Each function selects an attacker,
  usually the player nearest the ball, and invokes Player actions directly.
- player.py: Player control handle and high-level actions such as ``attack``,
  ``take_kickoff``, ``move_to_position``, and ``walk_to``. Add new skills there.
- utils/: movement, geometry, and obstacle-avoidance helpers such as
  ``opponent_goal``, ``dist``, and ``angle_to``.
- framework/: platform plumbing that users normally do not modify.

To change the playing style, primarily edit the Phase state machine, ``_act_*``
behaviors, and positioning formulas in this file.
"""

from __future__ import annotations

import logging
import math
from enum import Enum

from booster_agent_framework import AgentBase

from .framework.agent import SoccerAgentMixin
from .framework.types import KICKING_TEAM_NONE, Context, GameState, SetPlay
from .param import *
from .player import Player
from .utils import angle_to, clamp_inside_field, dist, opponent_goal, own_goal


_log = logging.getLogger(__name__)


# ======================================================================
# Phase state machine: match phase classification
# ======================================================================


class Phase(Enum):
    """Top-level match phase controlling normal play, restarts, and stops."""
    NORMAL = "normal"              # Normal contest while PLAYING
    OUR_KICKOFF = "our_kickoff"    # Our kickoff during early SET/PLAYING
    OPP_KICKOFF = "opp_kickoff"    # Opponent kickoff; keep clear
    OUR_SET_PLAY = "our_set_play"  # Our free kick, corner, or goal kick
    OPP_SET_PLAY = "opp_set_play"  # Opponent set play; keep clear
    READY = "ready"                # Move into READY positions
    STOPPED = "stopped"            # Non-kickoff SET, INITIAL, FINISHED, or stopped


def get_phase(context: Context) -> Phase:
    """Determine the current phase from the GameController state."""
    g = context.game
    if g is None:
        return Phase.STOPPED

    state = g.state

    # READY: move to ready positions.
    if state == GameState.READY:
        return Phase.READY

    # PLAYING: normal play or an active kickoff/set play.
    if state == GameState.PLAYING and not g.stopped:
        # For a set play, kicking_team identifies the team taking it.
        if g.set_play != SetPlay.NONE and g.kicking_team != KICKING_TEAM_NONE:
            our_team = context.team_id
            if g.kicking_team == our_team:
                return Phase.OUR_SET_PLAY
            else:
                return Phase.OPP_SET_PLAY

        # During the kickoff countdown, kicking_team identifies the taker.
        if g.secondary_time > 0 and g.kicking_team != KICKING_TEAM_NONE:
            our_team = context.team_id
            if g.kicking_team == our_team:
                return Phase.OUR_KICKOFF
            else:
                return Phase.OPP_KICKOFF

        # Normal play.
        return Phase.NORMAL

    # Remain stationary during SET, INITIAL, FINISHED, or a stoppage.
    return Phase.STOPPED

def get_set_play_type(context: Context) -> SetPlay:
    """Return the active set-play type, or ``SetPlay.NONE`` when unavailable.

    This reads the GameController's ``set_play`` field without identifying the
    taking team. :func:`get_phase` distinguishes OUR_SET_PLAY from OPP_SET_PLAY;
    this function only identifies the type.

    The seven possible values from framework.types.SetPlay are:
    - ``NONE``: no set play, such as normal play or a kickoff
    - ``DIRECT_FREE_KICK``: a direct free kick that may score immediately
    - ``INDIRECT_FREE_KICK``: another player must touch the ball before a goal
    - ``PENALTY_KICK``: a penalty kick
    - ``THROW_IN``: a kick-in from touch
    - ``GOAL_KICK``: a goal kick
    - ``CORNER_KICK``: a corner kick
    """
    g = context.game
    if g is None:
        return SetPlay.NONE
    return g.set_play


# ======================================================================
# Agent entry point
# ======================================================================


class SoccerSimAgent(SoccerAgentMixin, AgentBase):
    """3v3 SoccerSim agent."""

    player_class = Player

    def init_store(self, store) -> None:
        _log.info("init_store called")
        store.prev_phase = None       # Previous phase, used to detect transitions
        store.cur_phase = None
        store.kickoff_taker = None    # Locked taker ID, reselected for each kickoff
        store.normal_attacker = None
        store.defense_guard_id = None
        store.defense_presser_id = None
        store.defense_cover_id = None
        store.corner_receiver_id = None   # 角球阶段顶替 receiver 的锁

    @staticmethod
    def play(context: Context, players: list[Player], store) -> None:
        phase = get_phase(context)
        store.prev_phase = store.cur_phase
        store.cur_phase = phase

        # 【新增】离开我方定位球阶段时立刻释放角球顶替锁
        if phase != Phase.OUR_SET_PLAY:
            store.corner_receiver_id = None

        # Update ball velocity once per frame, before any role logic uses it.
        for p in players:
            p.update_ball_velocity(context)

        # Draw per-frame visualizations.
        _analyze_and_draw(context, players, store)

        # Draw the current phase as a label just outside the field.
        from .framework import debugdraw
        g = context.game
        game_state = g.state.value if g is not None else "none"
        set_play = g.set_play.value if g is not None else "none"
        secondary_time = g.secondary_time if g is not None else 0.0
        debugdraw.text(
            0.0, context.field.width / 2.0 + 0.2,
            f"phase={phase.value} state={game_state} set={set_play} secondary={secondary_time:.1f}",
            rgb=(1.0, 1.0, 0.0), ns="phase",
        )

        # Handle readiness and retain only players that can act this frame.
        # ensure_ready asynchronously gets up or switches to walk mode without
        # moving. Penalized players also prepare so they can rejoin immediately.
        # Penalized or unready players are excluded from role assignment to avoid
        # selecting an attacker who cannot move.
        active: list[Player] = []
        guard_pool: list[Player] = [] # add
        for p in players:
            ready = p.ensure_ready()
            if p.is_penalized:
                p.action = "penalized"     # May prepare, but cannot move
                p.stop()
            elif not ready:
                p.action = "fallen" if p.is_fallen else "switching_mode"
            elif p.pose is None:
                p.action = "no_pose"       # Exclude players with unknown positions
                p.stop()
            else:
                active.append(p)
            if p.pose is not None:
                guard_pool.append(p)       # 【新增】罚下者也能持有 guard 角色

        # Dispatch the team once per phase; _act_* owns team-wide role assignment.
        if phase == Phase.NORMAL:
            if TEST_KICK_COORD:
                _test_kick_power(context, active, store)
            else:
                _act_normal(context, active, store, guard_pool)
        elif phase == Phase.OUR_KICKOFF:
            _clear_normal_sticky(store)
            _act_our_kickoff(context, active, store)
        elif phase == Phase.OPP_KICKOFF:
            _clear_normal_sticky(store)
            _act_opp_kickoff(context, active)
        elif phase == Phase.OUR_SET_PLAY:
            _clear_normal_sticky(store)
            _act_our_set_play(context, active, store, guard_pool)
        elif phase == Phase.OPP_SET_PLAY:
            _clear_normal_sticky(store)
            _act_opp_set_play(context, active, store)
        elif phase == Phase.READY:
            _clear_normal_sticky(store)
            _act_ready(context, active)
        elif phase == Phase.STOPPED:
            _clear_normal_sticky(store)
            for p in active:
                p.action = "stopped"
                p.stop()

        # Draw every teammate last, including penalized, unready, and stopped
        # players, so markers remain visible during states such as SET.
        for p in players:
            _draw_teammate_marker(p)


def _clear_normal_sticky(store) -> None:
    store.normal_attacker = None
    # add
    store.normal_attacker = None
    store.defense_guard_id = None
    store.defense_presser_id = None
    store.defense_cover_id = None


def _player_dist_to_position(p: Player, target: tuple[float, float]) -> float:
    """Return infinity when the player's position is unknown."""
    pose = p.pose
    if pose is None:
        return math.inf
    return dist(pose.x, pose.y, *target)

# ============ add
def _select_guard_owner(context, pool, exclude=()):
    """名义 guard：位置已知队员里离己方球门最近者，可含罚下/倒地者。"""
    candidates = [p for p in pool if all(p is not e for e in exclude)]
    if not candidates:
        return None
    gx, gy = own_goal(context)
    return min(candidates, key=lambda p: _player_dist_to_position(p, (gx, gy)))
# ============ end

def _player_dist_to_ball(context: Context, p: Player) -> float:
    """Return a player's distance to the ball's current position."""
    ball = context.ball
    return (
        _player_dist_to_position(p, (ball.x, ball.y)) + _fallen_time_cost(p)
        if ball is not None else math.inf
    )


def _fallen_time_cost(p: Player) -> float:
    return FALLEN_COST if p.is_fallen else 0.0


def _select_closest_attacker(
    context: Context,
    players: list[Player],
    preferred_id: int | None = None,
) -> Player:
    """Select the player with the lowest effective distance to the ball.

    ``players`` must be nonempty, ready, and have known poses. Normal play and
    kickoffs share this selection logic.
    """
    ranked = [(p, _player_dist_to_ball(context, p)) for p in players]
    best, best_dist = min(ranked, key=lambda item: item[1])
    preferred = next((item for item in ranked if item[0].id == preferred_id), None)
    if (
        preferred is not None
        and preferred[1] <= best_dist + ATTACKER_KEEP_DIST_MARGIN_M
    ):
        return preferred[0]
    return best

# add
def _clear_defensive_roles(store) -> None:
    """离开防守阵型时清除角色锁定，避免下次防守沿用失效人选。"""
    store.defense_guard_id = None
    store.defense_presser_id = None
    store.defense_cover_id = None


def _select_sticky_role(
    players: list[Player],
    score,
    preferred_id: int | None,
) -> Player:
    """按 score 选最低分球员；旧人未明显落后时保留其角色。"""
    ranked = [(p, score(p)) for p in players]
    best, best_score = min(ranked, key=lambda item: item[1])
    preferred = next((item for item in ranked if item[0].id == preferred_id), None)
    if (
        preferred is not None
        and preferred[1] <= best_score + DEFENSE_ROLE_KEEP_MARGIN_M
    ):
        return preferred[0]
    return best


def _defensive_threat(context: Context):
    """选当前最具威胁的对手，供补位者盯防。

    没有"持球人"状态，因此只用公开位置估计：离己方球门更近、同时更接近
    球的对手优先。结果可能为 None，此时补位者退守球的己方一侧。
    """
    ball = context.ball
    if ball is None:
        return None
    gx, gy = own_goal(context)
    candidates = [
        (opponent_id, opponent)
        for opponent_id, opponent in context.opponents.items()
        if opponent.pose is not None
    ]
    if not candidates:
        return None

    def threat_score(item):
        pose = item[1].pose
        if pose is None:
            return math.inf
        return (
            dist(pose.x, pose.y, gx, gy)
            + DEFENSE_THREAT_BALL_WEIGHT
            * dist(pose.x, pose.y, ball.x, ball.y)
        )

    return min(candidates, key=threat_score)


def _cover_target(
    context: Context,
    presser: Player,
    threat,
) -> tuple[float, float] | None:
    """返回补位/盯防点：对手的球门侧，同时与逼抢者拉开距离。"""
    ball = context.ball
    if ball is None:
        return None

    threat_pose = threat[1].pose if threat is not None else None
    anchor = threat_pose if threat_pose is not None else ball
    gx, gy = own_goal(context)
    dx, dy = gx - anchor.x, gy - anchor.y
    length = math.hypot(dx, dy)
    if length < 1e-6:
        ux, uy = -1.0, 0.0
    else:
        ux, uy = dx / length, dy / length

    # 先站到威胁对手的球门侧；再确保站在球的己方一侧，形成补位深度。
    tx = min(
        anchor.x + ux * DEFENSE_COVER_GOAL_SIDE_M,
        ball.x - DEFENSE_COVER_BEHIND_BALL_M,
    )
    ty = anchor.y + uy * DEFENSE_COVER_GOAL_SIDE_M

    # 若补位点会与逼抢者重合，则横向错开，避免两名防守员围到同一点。
    presser_pose = presser.pose
    if presser_pose is not None and dist(
        tx, ty, presser_pose.x, presser_pose.y,
    ) < DEFENSE_COVER_MIN_PRESS_GAP_M:
        side = 1.0 if ty <= presser_pose.y else -1.0
        ty += side * DEFENSE_COVER_LATERAL_GAP_M

    return clamp_inside_field(context, tx, ty, margin=DEFENSE_FIELD_MARGIN_M)


def _act_defensive_normal(context: Context, players: list[Player], store) -> None:
    """我方半场防守：一人逼抢、一人补位/盯防、一人守门。"""
    ball = context.ball
    if ball is None or not players:
        return

    gx, gy = own_goal(context)
    guard = _select_sticky_role(
        players,
        lambda p: _player_dist_to_position(p, (gx, gy)),
        getattr(store, "defense_guard_id", None),
    )
    store.defense_guard_id = guard.id
    guard.guard()

    rest = [p for p in players if p is not guard]
    if not rest:
        return

    presser = _select_sticky_role(
        rest,
        lambda p: _player_dist_to_ball(context, p),
        getattr(store, "defense_presser_id", None),
    )
    store.defense_presser_id = presser.id
    presser.action = "defense:press"
    presser.attack()

    rest = [p for p in rest if p is not presser]
    if not rest:
        return

    threat = _defensive_threat(context)
    target = _cover_target(context, presser, threat)
    cover = _select_sticky_role(
        rest,
        lambda p: (
            _player_dist_to_position(p, target)
            if target is not None else math.inf
        ),
        getattr(store, "defense_cover_id", None),
    )
    store.defense_cover_id = cover.id
    threat_label = "ball" if threat is None else f"opp{threat[0]}"
    cover.action = f"defense:cover:{threat_label}"
    cover.move_to_position(target)

    # 3v3 正常只有一个剩余补位者；若人数更多，额外球员仍保持原有支援。
    for p in rest:
        if p is not cover:
            p.action = "support"
            p.support()
# end

# ========== add
def _normal_attack_plan(
    context: Context,
    ball_pos: tuple[float, float],
    receive_target: tuple[float, float] | None,
) -> tuple[float, float] | None:
    """射门 → 传球 → 贴脸解围 → 常规推进。每帧重算、无迟滞。

    None 表示用默认 plan_kick 朝球门推进，不踢边线。
    """
    goal_x = context.field.length / 2.0
    half_goal = context.field.goal_width / 2.0
    opponents = [
        (op.pose.x, op.pose.y)
        for op in context.opponents.values()
        if op.pose is not None
    ]

    def lane_clear(ax: float, ay: float, bx: float, by: float) -> bool:
        return all(
            _point_segment_distance(ox, oy, ax, ay, bx, by) > NORMAL_LANE_CLEAR_M
            for ox, oy in opponents
        )

    def shot_angle(tx: float, ty: float) -> float:
        v1x, v1y = goal_x - tx, -half_goal - ty
        v2x, v2y = goal_x - tx, half_goal - ty
        n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if n1 < 1e-6 or n2 < 1e-6:
            return 0.0
        cos_a = (v1x * v2x + v1y * v2y) / (n1 * n2)
        return math.acos(max(-1.0, min(1.0, cos_a)))

    bx, by = ball_pos

    # 敌方禁区内：无条件射门，贴脸也捅。绝不传球、绝不解围。
    in_box = bx >= goal_x - context.field.penalty_area_length
    if in_box:
        aim_x = goal_x + GOAL_TARGET_DEPTH_M   # 瞄门线后方，球已越线时也朝前
        for f in (0.0, -0.5, 0.5, -0.8, 0.8):
            aim = (aim_x, f * half_goal)
            if lane_clear(bx, by, *aim):
                return (angle_to(bx, by, *aim), KICK_POWER_DEFAULT)
        # 全被挡也捅门中心——禁区内捅一脚的期望远大于解围
        return (angle_to(bx, by, goal_x, 0.0), KICK_POWER_DEFAULT)
        
    # 我方禁区：第一优先级是把球清出危险区，不传不带不犹豫。
    own_box_edge = -goal_x + context.field.penalty_area_length   # -7 + 3 = -4
    if bx <= own_box_edge:
        half_w = context.field.width / 2.0
        side = 1.0 if by >= 0 else -1.0
        clear_to = (min(bx + 4.0, 0.0), side * (half_w - 1.2))   # 前场边路，留 1.2m 不出界
        return (angle_to(bx, by, *clear_to), NORMAL_CLEAR_POWER)

    # 判据1：角度够 + 球门内有一条通畅射门线 → 射（扫描多个瞄准点）
    if shot_angle(bx, by) >= math.radians(NORMAL_SHOOT_MIN_ANGLE_DEG):
        n = max(2, NORMAL_AIM_SAMPLES)
        for i in range(n):
            f = -NORMAL_AIM_LANE_FRAC + 2.0 * NORMAL_AIM_LANE_FRAC * i / (n - 1)
            aim = (goal_x, f * half_goal)
            if lane_clear(bx, by, *aim):
                return (angle_to(bx, by, *aim), KICK_POWER_DEFAULT)

    # 判据2：有前插接应点且传球线通畅 → 短传
    if receive_target is not None and lane_clear(bx, by, *receive_target):
        return (angle_to(bx, by, *receive_target), NORMAL_PASS_POWER)

    # 判据3：真贴脸且射传都不通 → 才往边路解围
    nearest = min((dist(bx, by, ox, oy) for ox, oy in opponents),
                  default=float("inf"))
    if bx <= 0 and nearest <= NORMAL_PRESS_DIST_M:
        half_w = context.field.width / 2.0
        side = 1.0 if by >= 0 else -1.0
        clear_to = (bx + 3.0, side * (half_w - 0.5))
        return (angle_to(bx, by, *clear_to), NORMAL_CLEAR_POWER)

    # 判据4：没窗口也没贴脸 → 朝球门方向继续推进，不踢边线
    return None
# ========== end

# ========== changes
def _act_normal(context: Context, players: list[Player], store, guard_pool=None) -> None:
    if not players:
        return
    ball = context.ball
    if ball is None:
        for p in players:
            p.stop()
        return
    ball_pos = (ball.x, ball.y)

    attacker = _select_closest_attacker(
        context, players, getattr(store, "normal_attacker", None),
    )
    store.normal_attacker = attacker.id
    guard_owner = _select_guard_owner(context, guard_pool, exclude=(attacker,))
    if guard_owner is not None and any(p is guard_owner for p in players):
        guard_owner.guard()
    rest = [p for p in players if p is not attacker and p is not guard_owner]

    # --- support：前场按约定接应点，后场用预测封堵 ---
    front = ball.x > NORMAL_FRONT_X_M
    receive_target = None
    if front and rest:
        candidates = _receive_candidates_for_set_play(context, SetPlay.THROW_IN, ball_pos)
        receive_target = _choose_safe_receive_target(context, ball_pos, candidates, rest[0])
    for p in rest:
        p.action = "support:front" if front else "support:back"
        p.support(receive_target=receive_target, use_prediction=not front)

    # --- attacker：每帧重算的射/传/解三分支 ---
    kick_plan = _normal_attack_plan(context, ball_pos, receive_target)
    attacker.action = "attack"
    attacker.attack(kick_plan=kick_plan)
# ========== end

    # 【改】名义 guard 从 guard_pool 选（含罚下/倒地者），但只有 active 者才执行
    guard_owner = _select_guard_owner(context, guard_pool, exclude=(attacker,))
    if guard_owner is not None and any(p is guard_owner for p in players):
        guard_owner.guard()

    rest = [p for p in players if p is not attacker and p is not guard_owner]

    # All other players support.
    for p in rest:
        p.action = "support"
        p.support()

# test function: 力度-距离标定。方向、起点、收脚时机全固定，只扫 power。
# 关键：收脚由固定帧数触发（TEST_KICK_HOLD_FRAMES），不再由球位移触发，
# 否则 power 越大球越快越过 0.15m、收脚越早，力度与接触时间被耦合成随机数。
def _test_kick_power(context, players, store):
    ball = context.ball
    if ball is None or not players:
        return
    p = players[0]
    pose = p.pose
    if pose is None:
        return

    # 方向彻底固定：朝 +x（长轴，空间最大）。不参与扫描。
    KICK_DIR = 0.0
    want_theta = 0.0

    state = getattr(store, "test_kick_state", None)
    if state is None:                       # 第一次进入：初始化轨迹与计数器
        store.test_kick_state = ("stage", 0.0, 0.0)
        store.test_kick_start = (ball.x, ball.y)
        store.test_kick_path = []
        store.test_kick_static = 0
        store.test_kick_hold = 0
        store.test_kick_ball_prev = (ball.x, ball.y)
        store.test_kick_ball_still = 0
        store.test_kick_contact = (0.0, 0.0, 0.0)  # (theta, ball_x_body, ball_y_body)
        state = store.test_kick_state

    name, tx, ty = state

    if name == "stage":
        # 球一直在滚：每帧用当前球位重算摆位点，绝不锁死入场那一帧的旧位置。
        tx, ty = ball.x - 0.3, ball.y
        d = dist(pose.x, pose.y, tx, ty)
        err = abs(math.atan2(math.sin(want_theta - pose.theta),
                             math.cos(want_theta - pose.theta)))
        # 球必须停稳，否则走到目标时球又滚走，击球点永远对不上。
        prev = store.test_kick_ball_prev
        ball_step = dist(ball.x, ball.y, prev[0], prev[1])
        store.test_kick_ball_prev = (ball.x, ball.y)
        store.test_kick_ball_still = (
            store.test_kick_ball_still + 1 if ball_step < 0.01 else 0
        )
        if d > 0.08 or err > 0.04 or store.test_kick_ball_still < 6:
            p.action = "test:stage"
            p.walk_to((tx, ty), face=want_theta)
        else:
            # 到位且球停稳：先核对击球几何，不合格则本轮作废重新摆位。
            dx = ball.x - pose.x
            dy = ball.y - pose.y
            ct = math.cos(pose.theta)
            st = math.sin(pose.theta)
            bx = dx * ct + dy * st      # ball_x_body：球在身前的距离，应≈0.3
            by = -dx * st + dy * ct     # ball_y_body：横向偏移，应≈0
            if not (0.15 <= bx <= 0.45 and abs(by) <= 0.12):
                p.action = "test:invalid"
                p.stop()
                store.test_kick_state = ("invalid", 0.0, 0.0)
            else:
                # 击球点合格：锁定球位，记录几何，开始固定时长踢球
                p.action = "test:kick"
                store.test_kick_state = ("kick", tx, ty)
                store.test_kick_start = (ball.x, ball.y)
                store.test_kick_path = [(ball.x, ball.y)]
                store.test_kick_static = 0
                store.test_kick_hold = 0
                store.test_kick_contact = (pose.theta, bx, by)
                p.kick(KICK_DIR, TEST_KICK_POWER)

    elif name == "kick":
        # 每帧用同一 power 更新同一个 kick 任务（backend 只在首帧 start）。
        # 喂满固定帧数后一次性 stop 收脚，使接触时间与 power 无关。
        store.test_kick_hold += 1
        p.action = "test:kick"
        p.kick(KICK_DIR, TEST_KICK_POWER)
        if store.test_kick_hold >= TEST_KICK_HOLD_FRAMES:
            p.stop()                        # release_kick -> kick_manager.stop()
            store.test_kick_state = ("track", tx, ty)

    elif name == "invalid":
        # 击球点不合格（球滚离/摆位失败），本轮作废，重新摆位再测。
        p.action = "test:invalid"
        p.stop()
        store.test_kick_state = ("stage", 0.0, 0.0)
        store.test_kick_ball_prev = (ball.x, ball.y)
        store.test_kick_ball_still = 0

    elif name == "track":
        p.action = "test:track"
        p.stop()
        path = store.test_kick_path
        last = path[-1]
        step = dist(ball.x, ball.y, last[0], last[1])
        if step > 0.01:
            path.append((ball.x, ball.y))
        store.test_kick_static = store.test_kick_static + 1 if step < 0.02 else 0
        if store.test_kick_static >= 8:     # 连续 8 帧几乎不动 = 球停了
            start = store.test_kick_start
            end = (ball.x, ball.y)
            straight = dist(start[0], start[1], end[0], end[1])
            path_len = 0.0
            for i in range(len(path) - 1):
                a, b = path[i], path[i + 1]
                path_len += dist(a[0], a[1], b[0], b[1])
            bearing = math.atan2(end[1] - start[1], end[0] - start[0])
            theta, bx, by = store.test_kick_contact
            # 球停在边线附近 = 距离被边界截断，这组数据不能用来标定力度。
            half_l = context.field.length / 2.0
            half_w = context.field.width / 2.0
            blocked = (
                abs(end[0]) >= half_l - 0.15 or abs(end[1]) >= half_w - 0.15
            )
            _log.info(
                "TESTKICK power=%.2f hold=%d theta=%.3f contact=(%.3f,%.3f) "
                "start=(%.3f,%.3f) end=(%.3f,%.3f) "
                "straight=%.3f path=%.3f bearing=%.3f frames=%d blocked=%d",
                TEST_KICK_POWER, store.test_kick_hold, theta, bx, by,
                start[0], start[1], end[0], end[1],
                straight, path_len, bearing, len(path), int(blocked),
            )
            store.test_kick_state = ("done", tx, ty)

    else:                                  # done：停住，等下一轮改 power
        p.action = "test:done"
        p.stop()

    for q in players[1:]:
        q.action = "test:stay"
        q.stop()
# ==========================

# ==========================
def _act_our_kickoff(context: Context, players: list[Player], store) -> None:
    """Lock the nearest kickoff taker, assign a guard, and leave others in support."""
    if not players:
        return

    active_ids = {p.id for p in players}
    if store.prev_phase != Phase.OUR_KICKOFF or store.kickoff_taker not in active_ids:
        # Select a new taker when entering the kickoff phase.
        store.kickoff_taker = _select_closest_attacker(context, players).id

    attacker_id = store.kickoff_taker
    attacker = next((p for p in players if p.id == attacker_id), None)
    if attacker is None:
        return

    attacker.action = "kickoff"
    attacker.kick(0.0, KICK_POWER_OUR_KICKOFF)

    rest = [p for p in players if p is not attacker]
    if rest:
        gx, gy = own_goal(context)
        guard = min(rest, key=lambda p: _player_dist_to_position(p, (gx, gy)))
        guard.guard()
        rest = [p for p in rest if p is not guard]

    for p in rest:
        p.action = "stay"
        p.stop()

# ============= changes
def _act_opp_kickoff(context: Context, players: list[Player]) -> None:
    """Guard with one player; two field players wait outside the center circle."""
    if not players:
        return
    gx, gy = own_goal(context)
    guard = min(players, key=lambda p: _player_dist_to_position(p, (gx, gy)))
    guard.guard()

    rest = [p for p in players if p is not guard]
    r = context.field.circle_radius
    defender_x = -r - OPP_KICKOFF_DEFENDER_BACK_OFFSET_M
    lateral = OPP_KICKOFF_DEFENDER_LATERAL_OFFSET_M
    slots = [(defender_x, -lateral), (defender_x, lateral)]
    for p, target in zip(rest, slots):
        p.action = "opp_kickoff:ready"
        p.walk_to(target, avoid_ball=True, avoid_robots=True)
# ============= end

# ============= add
def _set_play_stage_point(
    context: Context,
    ball: tuple[float, float],
    receive_target: tuple[float, float],
) -> tuple[float, float]:
    """Point behind the ball on the ball->receiver line."""
    dx, dy = receive_target[0] - ball[0], receive_target[1] - ball[1]
    distance = math.hypot(dx, dy)
    if distance < 1e-6:
        return clamp_inside_field(context, *ball, margin=0.3)
    ux, uy = dx / distance, dy / distance
    stage = (
        ball[0] - ux * SET_PLAY_TAKER_STAGE_M,
        ball[1] - uy * SET_PLAY_TAKER_STAGE_M,
    )
    return clamp_inside_field(context, *stage, margin=0.3)

def _set_play_taker_ready(
    context: Context,
    taker: Player,
    stage_point: tuple[float, float],
) -> bool:
    pose = taker.pose
    if pose is None:
        return False
    ball = context.ball
    if ball is None:
        return False
    # 在球后：相对摆位点的偏移足够小
    return _player_dist_to_position(taker, stage_point) <= SET_PLAY_RECEIVE_READY_M

def _set_play_receiver_ready(
    receiver: Player | None,
    receive_target: tuple[float, float],
) -> bool:
    if receiver is None:
        return False
    pose = receiver.pose
    if pose is None:
        return False
    return dist(pose.x, pose.y, *receive_target) <= SET_PLAY_RECEIVE_READY_M

def _set_play_pass_power(ball: tuple[float, float], target: tuple[float, float]) -> float:
    """Pass power; calibrate by distance later, constant for now."""
    return SET_PLAY_PASS_POWER

def _receive_candidates_for_set_play(
    context: Context,
    set_play: SetPlay,
    ball: tuple[float, float],
) -> list[tuple[float, float]]:
    """朝对方球门的扇形扫描候选接应点，不再按定位球类型给固定偏移。"""
    gx, gy = opponent_goal(context)
    bx, by = ball
    base = math.atan2(gy - by, gx - bx)
    half = math.radians(RECEIVE_SCAN_HALF_ANGLE_DEG)
    n = max(2, RECEIVE_SCAN_STEPS)
    candidates: list[tuple[float, float]] = []
    for r in RECEIVE_SCAN_RADII_M:
        for i in range(n):
            a = base - half + 2.0 * half * i / (n - 1)
            candidates.append((bx + r * math.cos(a), by + r * math.sin(a)))
    return candidates

def _point_segment_distance(
    px: float, py: float, ax: float, ay: float, bx: float, by: float,
) -> float:
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 < 1e-6:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

def _choose_safe_receive_target(
    context: Context,
    ball: tuple[float, float],
    candidates: list[tuple[float, float]],
    receiver: Player,
) -> tuple[float, float]:
    """淘汰传不到/射不进的点，其余按射门张角和到位距离打分取最高。"""
    goal_x = context.field.length / 2.0
    half_goal = context.field.goal_width / 2.0
    opponents = [
        (op.pose.x, op.pose.y)
        for op in context.opponents.values()
        if op.pose is not None
    ]

    def lane_clear(ax: float, ay: float, bx: float, by: float) -> bool:
        return all(
            _point_segment_distance(ox, oy, ax, ay, bx, by) > RECEIVE_LANE_CLEAR_M
            for ox, oy in opponents
        )

    def shot_angle(tx: float, ty: float) -> float:
        v1x, v1y = goal_x - tx, -half_goal - ty
        v2x, v2y = goal_x - tx, half_goal - ty
        n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if n1 < 1e-6 or n2 < 1e-6:
            return 0.0
        cos_a = (v1x * v2x + v1y * v2y) / (n1 * n2)
        return math.acos(max(-1.0, min(1.0, cos_a)))

    rp = receiver.pose
    best = None
    best_score = float("-inf")
    for candidate in candidates:
        target = clamp_inside_field(context, *candidate, margin=0.3)
        if dist(*ball, *target) < THROW_RECEIVE_MIN_PASS_M:
            continue
        if not lane_clear(ball[0], ball[1], target[0], target[1]):
            continue
        if not lane_clear(target[0], target[1], goal_x, 0.0):
            continue
        angle_score = shot_angle(*target) / math.pi
        arrive = dist(rp.x, rp.y, *target) if rp is not None else 0.0
        arrive_score = min(1.0, arrive / RECEIVE_MAX_RUN_M)
        score = RECEIVE_ANGLE_WEIGHT * angle_score - RECEIVE_ARRIVE_WEIGHT * arrive_score
        if score > best_score:
            best_score, best = score, target

    if best is not None:
        return best
    return clamp_inside_field(context, *candidates[0], margin=0.3)


def _run_our_set_play(
    context: Context,
    players: list[Player],
    store,
    set_play: SetPlay,
    guard_pool=None,
) -> None:
    ball = context.ball
    if ball is None or not players:
        for p in players:
            p.stop()
        return
    if guard_pool is None:
        guard_pool = players

    ball_pos = (ball.x, ball.y)

    # --- 1. taker：选人逻辑不变 ---
    taker = _select_closest_attacker(
        context, players, getattr(store, "normal_attacker", None)
    )
    store.normal_attacker = taker.id

    # --- 2. 【新增】读出角球顶替锁 ---
    locked = getattr(store, "corner_receiver_id", None)
    locked_player = (
        next((p for p in players if p.id == locked), None)
        if locked is not None else None
    )

    # --- 3. 【改】名义 guard：排除 taker 和已锁定的 receiver ---
    guard_owner = _select_guard_owner(
        context, guard_pool,
        exclude=(taker, locked_player) if locked_player is not None else (taker,),
    )

    # --- 4. 【改】receiver 候选 + 顶替 ---
    rest = [p for p in players if p is not taker and p is not guard_owner]
    if locked_player is not None:
        receiver = locked_player
        rest = [p for p in rest if p is not locked_player]
    else:
        receiver = rest[0] if rest else None
        # 无接应者 → 让可执行的 guard 顶替，本帧从 guard 位拿掉并上锁
        if (receiver is None and guard_owner is not None
                and any(p is guard_owner for p in players)):
            receiver = guard_owner
            guard_owner = None
            if set_play == SetPlay.CORNER_KICK:
                store.corner_receiver_id = receiver.id

    # --- 5. 仍无接应者 → 回退基线 ---
    if receiver is None:
        store.corner_receiver_id = None
        _act_normal(context, players, store, guard_pool)
        return

    # --- 6. 【改】守门 + 其余 support ---
    if guard_owner is not None and any(p is guard_owner for p in players):
        guard_owner.guard()
    for p in rest:
        if p is not receiver:
            p.action = "support"
            p.support()

    # --- 7. 算接应点 + 摆位点（未改） ---
    candidates = _receive_candidates_for_set_play(context, set_play, ball_pos)
    receive_target = _choose_safe_receive_target(context, ball_pos, candidates, receiver)
    stage_point = _set_play_stage_point(context, ball_pos, receive_target)

    # --- 8. 接应者走向接应点（未改） ---
    receiver.action = "set_play:receive"
    receiver.move_to_position(receive_target)

    # --- 9. 闸门（仅新增一处清锁） ---
    pass_direction = angle_to(ball.x, ball.y, *receive_target)
    pass_power = _set_play_pass_power(ball_pos, receive_target)

    receiver_ready = _set_play_receiver_ready(receiver, receive_target)
    if receiver_ready:
        store.corner_receiver_id = None   # 【新增】到达接应点即解锁

    if not receiver_ready:
        taker.action = "set_play:wait_receiver"
        taker.attack(receive_target, allow_kick=False, avoid_robots=True)
    else:
        taker.action = "set_play:pass"
        taker.attack(
            receive_target,
            kick_plan=(pass_direction, pass_power),
            avoid_robots=True,
        )
# ============== end

# ============== changes
def _act_our_set_play(context: Context, players: list[Player], store, guard_pool=None) -> None:
    """Our set play: shared ready-gate framework, type-specific receive points."""
    set_play = get_set_play_type(context)
    if set_play != SetPlay.CORNER_KICK:
        store.corner_receiver_id = None
    if set_play in (SetPlay.THROW_IN, SetPlay.CORNER_KICK, SetPlay.GOAL_KICK):
        _run_our_set_play(context, players, store, set_play, guard_pool)
        return
    _act_normal(context, players, store, guard_pool)
# ============== end

def _act_opp_set_play(context: Context, players: list[Player], store) -> None:
    """Retreat directly from the ball; wait until the official phase changes."""
    ball = context.ball
    # Account for walk_to's arrival tolerance when targeting the 1.5 m boundary.
    radius = OPP_SET_PLAY_CLEARANCE_M + ARRIVE_DIST
    half_l = context.field.length / 2.0 - OPP_SET_PLAY_FIELD_MARGIN_M
    half_w = context.field.width / 2.0 - OPP_SET_PLAY_FIELD_MARGIN_M
    for p in players:
        pose = p.pose
        p.action = "opp_set:wait"
        if ball is None or pose is None:
            p.stop()
            continue
        if dist(pose.x, pose.y, ball.x, ball.y) >= OPP_SET_PLAY_CLEARANCE_M:
            p.stop()
            continue

        # The radial exit is shortest. At the field edge, also consider the
        # retreat circle's intersections with the in-field boundary.
        outward = angle_to(ball.x, ball.y, pose.x, pose.y)
        candidates = [(
            ball.x + math.cos(outward) * radius,
            ball.y + math.sin(outward) * radius,
        )]
        for x in (-half_l, half_l):
            remaining = radius ** 2 - (x - ball.x) ** 2
            if remaining >= 0.0:
                offset = math.sqrt(remaining)
                candidates.extend((x, ball.y + sign * offset) for sign in (-1.0, 1.0))
        for y in (-half_w, half_w):
            remaining = radius ** 2 - (y - ball.y) ** 2
            if remaining >= 0.0:
                offset = math.sqrt(remaining)
                candidates.extend((ball.x + sign * offset, y) for sign in (-1.0, 1.0))
        candidates = [
            t for t in candidates
            if t == clamp_inside_field(context, *t, margin=OPP_SET_PLAY_FIELD_MARGIN_M)
        ]
        if not candidates:
            p.stop()
            continue

        px, py = pose.x, pose.y
        target = min(candidates, key=lambda t: dist(px, py, *t))
        # Short omnidirectional steps follow the retreat line directly.
        # Do not invoke path avoidance: the movement is away from the ball.
        length = dist(pose.x, pose.y, *target)
        ratio = min(1.0, OMNI_DIST / (2.0 * length))
        step = (
            pose.x + (target[0] - pose.x) * ratio,
            pose.y + (target[1] - pose.y) * ratio,
        )
        p.action = "opp_set:retreat"
        p.walk_to(step, face=angle_to(pose.x, pose.y, ball.x, ball.y))


def _act_ready(context: Context, players: list[Player]) -> None:
    """Move each player to a ready position."""
    game = context.game
    our_kickoff = game is not None and game.kicking_team == context.team_id
    field = context.field
    # Our kickoff priority: center-circle edge, goal-area center, then left side.
    if our_kickoff:
        if len(players) >= 1:
            p1 = players[0]
            p1.action = "ready"
            p1.walk_to(
                (-field.circle_radius, 0.0),
                face=0.0,
                avoid_ball=True,
                avoid_robots=True,
            )
        if len(players) >= 2:
            p2 = players[1]
            p2.action = "ready"
            p2.walk_to(
                (-field.length / 2.0 + field.goal_area_length, 0.0),
                face=0.0,
                avoid_ball=True,
                avoid_robots=True,
            )
        if len(players) >= 3:
            p3 = players[2]
            p3.action = "ready"
            p3.walk_to(
                (-0.5, field.circle_radius + 2),
                face=0.0,
                avoid_ball=True,
                avoid_robots=True,
            )

# =========== changes
    # Opponent kickoff: keeper centered; two field players outside the center
    # circle on the same horizontal line.
    else:
        defender_x = -field.circle_radius - READY_OPP_KICKOFF_CIRCLE_GAP_M
        lateral = READY_OPP_KICKOFF_LATERAL_OFFSET_M
        if len(players) >= 1:
            p1 = players[0]
            p1.action = "ready"
            p1.walk_to(
                (defender_x, -lateral),
                face=0.0, avoid_ball=True, avoid_robots=True,
            )
        if len(players) >= 2:
            p2 = players[1]
            p2.action = "ready"
            p2.walk_to(
                (-field.length / 2.0 + field.goal_area_length, 0.0),
                face=0.0, avoid_ball=True, avoid_robots=True,
            )
        if len(players) >= 3:
            p3 = players[2]
            p3.action = "ready"
            p3.walk_to(
                (defender_x, lateral),
                face=0.0, avoid_ball=True, avoid_robots=True,
            )
# =========== end


# ======================================================================
# Match visualization: ball position and each player's distance to the ball
# ======================================================================

def _draw_teammate_marker(p: Player) -> None:
    """Draw teammates in red, using cubes while kicking and spheres otherwise.

    This runs for every player each frame regardless of phase, penalty, or
    readiness. The label contains the player ID and current high-level action
    (``p.action``), with ``[KICK]`` appended while kicking. Shape also indicates
    whether the player is in the kicking state.
    """
    from .framework import debugdraw

    pose = p.pose
    if pose is None:
        return
    red = (1.0, 0.2, 0.2)
    if p.is_kicking:
        debugdraw.cube(pose.x, pose.y, rgb=red, scale=0.38, ns="teammate")
    else:
        debugdraw.point(pose.x, pose.y, rgb=red, scale=0.3, ns="teammate")
    kick_tag = " [KICK]" if p.is_kicking else ""
    label = f"{p.id}:{p.action}{kick_tag}"
    debugdraw.text(pose.x, pose.y, label, rgb=(1.0, 0.9, 0.6), ns="teammate_id")


def _analyze_and_draw(context: Context, players: list[Player], store) -> None:
    """Calculate player-to-ball distances and draw them each frame.

    This no longer depends on the analysis module; distances use the ball's
    current position.
    """
    from .framework import debugdraw

    ball = context.ball

    # Nothing can be drawn when the ball is not visible.
    if ball is None:
        return

    # 1. Draw the ball's current position as a green point.
    debugdraw.point(ball.x, ball.y, rgb=(0.0, 1.0, 0.0), scale=0.2, ns="ball_current")

    # 2. Draw distance labels: red for teammates and blue for opponents.
    for p in players:
        pose = p.pose
        if pose is None:
            continue
        d = dist(pose.x, pose.y, ball.x, ball.y)
        debugdraw.text(
            pose.x + 0.3, pose.y - 0.3, f"{d:.1f}m",
            rgb=(1.0, 0.6, 0.6), ns="dist_ours",
        )
    for r in context.opponents.values():
        pose = r.pose
        if pose is None:
            continue
        d = dist(pose.x, pose.y, ball.x, ball.y)
        debugdraw.text(
            pose.x + 0.3, pose.y - 0.3, f"{d:.1f}m",
            rgb=(0.6, 0.6, 1.0), ns="dist_opp",
        )
