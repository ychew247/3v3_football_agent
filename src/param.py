"""Central configuration point for strategy tuning.

This module contains tunable strategy, movement, kicking, and obstacle
avoidance parameters. Existing values were moved here from their original
modules; make future parameter adjustments here first.
"""

from __future__ import annotations

import math


# ======================================================================
# Kick power
# ======================================================================

# Player.kick() clamps power to this range. Unsupported values may cause a fall.
KICK_POWER_MIN = 1.0
KICK_POWER_MAX = 10.0

# Kick power during normal play.
KICK_POWER_DEFAULT = 5.0
KICK_POWER_BACKFIELD = 5.0
KICK_POWER_OUR_KICKOFF = 5.0
TEST_KICK_COORD = False
TEST_KICK_POWER = 1.0       # 力度-距离标定：每轮仿真只改这个值
# 固定踢球持续帧数（30Hz）。收脚时机固定后，power 才是唯一变量。
TEST_KICK_HOLD_FRAMES = 15

# ======================================================================
# Player movement control
# ======================================================================

ARRIVE_DIST = 0.15             # Target arrival threshold (m)
OMNI_DIST = 1.0                # Use omnidirectional control below this distance
TURN_THRESHOLD = 0.5           # Turn in place above this heading error (rad)
MAX_LINEAR = 2.0               # Maximum commanded forward speed (m/s)
MAX_ANGULAR = 2.0              # Maximum commanded angular speed (rad/s)
LINEAR_GAIN = 1.5              # Translation proportional gain
ANGULAR_GAIN = 2.0             # Rotation proportional gain


# ======================================================================
# Player kicking and shot planning
# ======================================================================

KICK_ENTER_M = 2.0             # Enter kicking state below this ball distance
KICK_EXIT_M = 2.5              # Leave kicking state above this ball distance
CHASE_BEHIND_M = 0.35          # Distance behind the ball while chasing


# ======================================================================
# Player skill parameters: guarding and support
# ======================================================================

GUARD_FACE_BALL = True
GUARD_THREAT_ENTER_X = 0.0
GUARD_THREAT_EXIT_X = 1.3

SUPPORT_DIST_M = 3.0

# ======================================================================
# Normal-phase strategy
# ======================================================================

ATTACKER_KEEP_DIST_MARGIN_M = 0.3  # Prevent attacker-selection oscillation

FALLEN_COST = 10.0  # Distance penalty assigned to a fallen player (m)


# ======================================================================
# Kickoff and set-play strategy
# ======================================================================

# Kickoff
KICKOFF_STAGE_M = 2.0
KICKOFF_FRONT_MARGIN = 0.1
KICKOFF_LATERAL_TOL = 0.35

CENTER_LEAVE_DIST_M = 0.15 # Distance from center at which the ball counts as moved

OPP_SET_WALL_DIST_M = 2.0 # Blocking distance during an opponent kickoff

# Opponent set plays: retreat threshold and field boundary margin (m).
OPP_SET_PLAY_CLEARANCE_M = 1.5
OPP_SET_PLAY_FIELD_MARGIN_M = 0.3


# ======================================================================
# Positioning and avoidance
# ======================================================================

OPPONENT_RESTART_AVOID_M = 1.65
CIRCLE_MARGIN_M = 0.3


# ======================================================================
# Kick-target geometry
# ======================================================================

GOAL_TARGET_DEPTH_M = 0.25              # Kick target depth inside the goal (m)

# ======================================================================
# Obstacle geometry
# ======================================================================

BALL_OBSTACLE_RADIUS = 0.5              # Ball obstacle radius (m)
OPPONENT_RADIUS = 0.55                  # Opponent robot radius (m)
TEAMMATE_RADIUS = 0.48                  # Teammate robot radius (m)
SAFETY_MARGIN = 0.22                    # General safety margin (m)

GOAL_DEPTH = 0.6                        # Goal depth used for obstacle modeling (m)
POST_RADIUS = 0.18                      # Goal-post radius (m)
NET_RADIUS = 0.20                       # Goal-net sample radius (m)
NET_STEP = 0.35                         # Goal-net sampling interval (m)

START_IGNORE = 0.0                      # Ignore obstacles near the start (m)
TARGET_IGNORE = 0.0                     # Ignore obstacles near the target (m)

# ======================================================================
# Global path planner (A* grid planner)
# ======================================================================

USE_GLOBAL_PATH_PLANNER = True          # Fall back to local VFH when disabled
GLOBAL_GRID_RESOLUTION_M = 0.35         # Grid cell size; smaller is finer (m)
GLOBAL_FIELD_MARGIN_M = 0.25            # Extra field margin for boundary paths (m)
GLOBAL_OBSTACLE_MARGIN_M = 0.10         # Additional obstacle inflation radius (m)
GLOBAL_PATH_LOOKAHEAD_M = 0.9           # Lookahead distance along the path (m)

# ======================================================================
# Local path planner (VFH direction scan)
# ======================================================================

PLAN_LOOKAHEAD = 1.2                    # Forward probe length (m)
PLAN_CLEARANCE = 0.35                   # Minimum clearance for a candidate (m)
PLAN_STEP = math.radians(15)            # Candidate direction scan step (rad)
PLAN_MAX_OFFSET = math.radians(100)     # Maximum offset from target heading (rad)

# ======================================================================
# Visualization
# ======================================================================

KICK_TARGET_MARK_SIZE_M = 0.18


# ===== 三角色防守阵型（队友新增） =====
DEFENSE_ACTIVATE_X = 0.0              # 球 x 小于等于该值（进入我方半场）启用防守阵型
DEFENSE_ROLE_KEEP_MARGIN_M = 0.45     # 防守角色切换需明显更优，避免每帧换人
DEFENSE_THREAT_BALL_WEIGHT = 0.35     # 威胁评分里"离球距离"的权重
DEFENSE_COVER_GOAL_SIDE_M = 0.9       # 补位者站到威胁对手球门侧的距离
DEFENSE_COVER_BEHIND_BALL_M = 1.0     # 补位点至少退到球己方一侧这么远
DEFENSE_COVER_MIN_PRESS_GAP_M = 1.1   # 补位点与逼抢者小于此距离时横向错开
DEFENSE_COVER_LATERAL_GAP_M = 0.8     # 横向错开量
DEFENSE_FIELD_MARGIN_M = 0.35         # 补位点夹进场地时留的边界余量

# ===== 守门员横移（队友新增） =====
GUARD_LATERAL_TRACK_GAIN = 0.65       # 目标 y = home_y + ball.y * 该增益
GUARD_LATERAL_MAX_OFFSET_M = 1.3      # 横移相对 home_y 的最大偏移
GUARD_LATERAL_DEADBAND_M = 0.08       # 死区：目标变化小于它则不更新，防抖

# ===== 对方开球站位（队友新增） =====
READY_OPP_KICKOFF_CIRCLE_GAP_M = 0.35 # READY：中圈外退避距离
READY_OPP_KICKOFF_LATERAL_OFFSET_M = 0.75  # READY：两人横向偏移
OPP_KICKOFF_DEFENDER_BACK_OFFSET_M = 1.8   # 开球窗口：退到中圈外 1.8m
OPP_KICKOFF_DEFENDER_LATERAL_OFFSET_M = 0.9 # 开球窗口：两人横向偏移

# ===== 我方定位球通用框架 =====
SET_PLAY_TAKER_STAGE_M = 1.5        # 发球者站到球后多远（>球障碍0.6+网格0.35，A* 才绕得开）
SET_PLAY_STAGE_LATERAL_TOL_M = 0.35 # 发球者横向对齐容差
SET_PLAY_RECEIVE_READY_M = 0.35     # 接应者到点判定容差
SET_PLAY_RECEIVE_ARRIVE_M = 0.25    # move_to_position 到达阈值（配合 walk_to 的 ARRIVE_DIST）
SET_PLAY_WAIT_TIMEOUT_S = 30.0      # 等待接应者超时（先放很长，后期手调）

SET_PLAY_PASS_POWER = 4.2           # 默认传球力度（可按距离标定后再调）

# 界外球接应点
THROW_RECEIVE_FORWARD_M = 2.5       # 向前（+x）多远
THROW_RECEIVE_INFIELD_M = 1.5       # 向场内偏移多少
THROW_RECEIVE_MIN_PASS_M = 3.2      # 接应点离球至少多远
# 角球接应点
CORNER_RECEIVE_X_FROM_GOAL_M = 2.5  # 离己方/对方球门线多远（按角球侧）
CORNER_RECEIVE_LATERAL_M = 0.0      # 向场内偏移
# 球门球接应点
GOAL_KICK_RECEIVE_X_M = 7.0         # 从球门线向前多远
GOAL_KICK_RECEIVE_LATERAL_M = 1.0   # 横向偏移

# 定位球接应点：以球为中心、朝对方球门的扇形扫描
RECEIVE_SCAN_RADII_M = (3.2, 4.0, 4.8)   # 传球距离档位（m）
RECEIVE_SCAN_HALF_ANGLE_DEG = 40.0       # 相对"球→对方球门"方向的半张角
RECEIVE_SCAN_STEPS = 5                   # 每档半径的角度采样数（含端点）
RECEIVE_LANE_CLEAR_M = 0.65              # 传球/射门线离对手的最小净空
RECEIVE_MAX_RUN_M = 10.0                 # 到位距离归一化基准
RECEIVE_ANGLE_WEIGHT = 2.0               # 射门张角权重（归一后）
RECEIVE_ARRIVE_WEIGHT = 1.0              # 到位距离惩罚权重（归一后）

# ===== 球速预测（support 后场封堵用） =====
BALL_PREDICT_S = 0.15          # 外推时长（秒）
BALL_VEL_MAX = 8.0             # 球速上限（m/s），超过视为噪声
BALL_VEL_SMOOTH = 0.5          # 速度平滑，越小越稳

# ===== NORMAL 前后场与决策树 =====
NORMAL_FRONT_X_M = 0.0             # 球 x 大于此值算前场
NORMAL_SHOOT_MIN_ANGLE_DEG = 30.0  # 射门最小张角，小于就别射
NORMAL_LANE_CLEAR_M = 0.65         # 传球/射门线离对手的最小净空
NORMAL_PASS_POWER = 3.0            # 传球力度（低，防接不住）
NORMAL_CLEAR_POWER = 2.0           # 解围力度（按你实测的力度-距离再调）

NORMAL_PRESS_DIST_M = 1.05          # 真贴脸：两机中心距小于此才算被贴死
NORMAL_AIM_LANE_FRAC = 0.8          # 球门瞄准点覆盖到门半宽的 80%
NORMAL_AIM_SAMPLES = 5              # 球门内瞄准点数量


