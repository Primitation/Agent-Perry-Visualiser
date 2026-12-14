"""Every number the viewer uses, by name (STRUCTURE.md: no magic numbers)."""

FRAME_SECONDS = 0.08        # one clock tick (spinner frame), 10 per turn
POLL_SECONDS = 0.5          # live run: re-read solution.json this often
PLAY_STEP_SECONDS = 1.2     # Trace: one step per this while playing
STATUS_SECONDS = 4.0        # how long a status message stays
STALE_SECONDS = 30.0        # live data older than this shows "stale"

WIDE, MEDIUM = 120, 80      # breakpoints (STRUCTURE.md §7.5)
TOO_SMALL = (60, 20)
NAV_MIN, NAV_MAX, NAV_SHARE = 30, 46, 0.27
SIDE_MIN, SIDE_MAX, SIDE_SHARE = 30, 40, 0.25
INSPECTOR_UNDER = 12        # inspector height when it goes under

METER_WARN = 0.8            # gauges turn yellow from 80 % of a budget
MASK_KEEP = 4               # secrets: last 4 characters stay visible
LOG_LINES = 200             # live run: stderr lines kept
SCROLL_PAGE = 10            # PgUp/PgDn inside a long text

KEY_CHECK_TIMEOUT = 15.0    # seconds for one key check request
TOOLS_TIMEOUT = 60.0        # listing an MCP server's tools

# Budgets when the project config cannot be read (the moulinette limits).
DEFAULT_LIMITS = {
    "mbpp": (10, 6_000, 1_500, 120.0),
    "swebench": (30, 300_000, 10_000, 900.0),
}
