"""Base Goal 1.0 — cycles, their targets, goals, key results, check-ins and reviews.

Measured on 2026-11-20 against `goal.base.com.vn/extapi/v1` with an
`access_token_v2` key (22 cycles, 76 targets, 13 goals, 4 key results,
21 check-ins, 4 reviews, 37 goal log entries, 8 teams, 5 departments):

* `cycle/list`, `team/list` and `dept/list` answer whole in one response; a
  `page` argument is ignored (pages 1 and 2 return the same 22 cycles)
* `cycle/get.full` takes the cycle's `path` (not its `id`, which answers
  empty) and returns its `targets`, `goals`, `krs`, `checkins` and `reviews`
  in one call, so five streams share one request per cycle
* the key results and check-ins `cycle/get.full` returns are exactly those
  `goal/get.full` returns goal by goal (4 and 21 both ways), so they are read
  per cycle; `goal/get.full` is read only for what it alone has, the logs
* no `username` is needed: the key names the tenant, and an unknown username
  turns the answer into an HTML error page

Why every sync reads everything
-------------------------------

Nothing here filters on the server: `cycle/list` and `cycle/get.full` ignore
`updated_from` (a future mark still returns all 22 cycles and every row), and
there is no tenant-wide list of goals, key results, check-ins or reviews (16
such paths probed, all 404). A cursor could only drop rows after they are
read, so the streams are full refresh. A full sync is about 153 calls, ~40 s:
each of the five per-cycle streams re-reads `cycle/get.full` because a
declarative stream cannot share another's response. Folding them into one
nested `cycle_detail` stream would cut that to ~60 calls but hand every
consumer arrays to unpack in dbt; at this volume the separate tables are the
better trade. `goal_log` iterates every goal every sync (see `Parent`), so
nothing is skipped if `goal` ever becomes incremental.

The reference YAML sent `username: linhdata` with every call; that is a
person's account baked into a product connector, and it is not needed.
"""

from __future__ import annotations

from ._shared import BaseConnector, Parent, Stream

#: Each stream below reads the same `cycle/get.full` answer, cycle by cycle.
_PER_CYCLE = Parent(stream="cycle", inject="path", parent_key="path")


def _from_cycle(name: str, collection: str, note: str) -> Stream:
    return Stream(name=name, path="cycle/get.full", collection=(collection,),
                  parent=_PER_CYCLE, paginate=False, note=note)


GOAL = BaseConnector(
    app="goal",
    title="Base Goal",
    summary="OKR and KPI cycles with their targets, goals, key results, check-ins and reviews.",
    summary_vi="Chu kỳ OKR/KPI cùng mục tiêu, goal, kết quả then chốt, check-in và đánh giá.",
    url_base="https://goal.{domain}/extapi/v1/",
    docs_url="https://goal.base.vn/",
    streams=(
        Stream(name="cycle", path="cycle/list", collection=("cycles",),
               paginate=False, fields={"path": "string", "name": "string"},
               note="Goal cycles (month, quarter, year)."),
        _from_cycle("target", "targets", "Company, department and team targets of each cycle."),
        _from_cycle("goal", "goals", "Goals (objectives) of each cycle."),
        _from_cycle("kr", "krs", "Key results of each cycle's goals."),
        _from_cycle("checkin", "checkins", "Check-ins on goals and key results."),
        _from_cycle("review", "reviews", "Self and manager reviews of each cycle."),
        Stream(name="goal_log", path="goal/get.full", collection=("logs",),
               parent=Parent(stream="goal", inject="id"), paginate=False,
               note="Change history of each goal; one call per goal."),
        Stream(name="team", path="team/list", collection=("teams",), paginate=False,
               note="Goal teams."),
        Stream(name="dept", path="dept/list", collection=("depts",), paginate=False,
               note="Departments as Goal sees them."),
    ),
)
