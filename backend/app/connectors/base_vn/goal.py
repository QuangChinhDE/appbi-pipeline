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

from ._shared import BaseConnector, FieldDoc, Parent, Stream

#: Each stream below reads the same `cycle/get.full` answer, cycle by cycle.
_PER_CYCLE = Parent(stream="cycle", inject="path", parent_key="path")


def _from_cycle(name: str, collection: str, note: str,
                field_docs: dict[str, FieldDoc] | None = None) -> Stream:
    return Stream(name=name, path="cycle/get.full", collection=(collection,),
                  parent=_PER_CYCLE, paginate=False, note=note,
                  field_docs=field_docs or {})


#: Shared across goal, key result and check-in -- they measure the same way.
_METRIC_DOCS = {
    "metric_id": FieldDoc(
        description="Id of the metric the item is measured by.",
        description_vi="Id chỉ số dùng để đo lường mục."),
    "current_value": FieldDoc(
        description="The current measured value.",
        description_vi="Giá trị đo lường hiện tại."),
    "initial": FieldDoc(
        description="The starting value.",
        description_vi="Giá trị ban đầu."),
    "target": FieldDoc(
        description="The target value to reach.",
        description_vi="Giá trị mục tiêu cần đạt."),
    "weight": FieldDoc(
        description="The item's weight in its parent's score.",
        description_vi="Trọng số của mục trong điểm của mục cha."),
    "confidence": FieldDoc(
        description="The owner's confidence in reaching the target.",
        description_vi="Mức độ tự tin của chủ sở hữu về việc đạt mục tiêu."),
    "start_time": FieldDoc(
        description="When the item starts, as a Unix timestamp.",
        description_vi="Thời điểm mục bắt đầu, dạng Unix timestamp."),
    "end_time": FieldDoc(
        description="When the item ends, as a Unix timestamp.",
        description_vi="Thời điểm mục kết thúc, dạng Unix timestamp."),
}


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
        _from_cycle("goal", "goals", "Goals (objectives) of each cycle.",
                    field_docs={
                        **_METRIC_DOCS,
                        "target_id": FieldDoc(
                            description="Id of the target this goal rolls up to.",
                            description_vi="Id mục tiêu mà goal này đóng góp vào."),
                        "target_name": FieldDoc(
                            description="Name of the target this goal rolls up to.",
                            description_vi="Tên mục tiêu mà goal này đóng góp vào."),
                        "grade": FieldDoc(
                            description="The goal's final grade.",
                            description_vi="Điểm xếp loại cuối cùng của goal."),
                        "rating": FieldDoc(
                            description="The goal's rating.",
                            description_vi="Mức đánh giá của goal."),
                        "score": FieldDoc(
                            description="The goal's score.",
                            description_vi="Điểm số của goal."),
                        "state": FieldDoc(
                            description="The goal's current state.",
                            description_vi="Trạng thái hiện tại của goal."),
                        "committed": FieldDoc(
                            description="Whether the goal is committed.",
                            description_vi="Goal có được cam kết hay không."),
                        "self_review": FieldDoc(
                            description="The owner's self review of the goal.",
                            description_vi="Tự đánh giá của chủ sở hữu về goal."),
                        "manager_review": FieldDoc(
                            description="The manager's review of the goal.",
                            description_vi="Đánh giá của quản lý về goal."),
                        "privacy": FieldDoc(
                            description="The goal's privacy setting.",
                            description_vi="Thiết lập riêng tư của goal."),
                    }),
        _from_cycle("kr", "krs", "Key results of each cycle's goals.",
                    field_docs={
                        **_METRIC_DOCS,
                        "goal_id": FieldDoc(
                            description="Id of the goal this key result belongs to.",
                            description_vi="Id goal mà kết quả then chốt này thuộc về."),
                        "result": FieldDoc(
                            description="The recorded result of the key result.",
                            description_vi="Kết quả đã ghi nhận của kết quả then chốt."),
                        "workload": FieldDoc(
                            description="The key result's workload weighting.",
                            description_vi="Trọng số khối lượng công việc của kết quả then chốt."),
                    }),
        _from_cycle("checkin", "checkins", "Check-ins on goals and key results.",
                    field_docs={
                        "metric_id": _METRIC_DOCS["metric_id"],
                        "current_value": _METRIC_DOCS["current_value"],
                        "result": FieldDoc(
                            description="The result recorded at check-in.",
                            description_vi="Kết quả ghi nhận tại thời điểm check-in."),
                        "obj_id": FieldDoc(
                            description="Id of the goal or key result the check-in is on.",
                            description_vi="Id goal hoặc kết quả then chốt mà check-in áp dụng."),
                        "subtype": FieldDoc(
                            description="Whether the check-in is on a goal or a key result.",
                            description_vi="Check-in áp dụng cho goal hay cho kết quả then chốt."),
                        "workload": FieldDoc(
                            description="The workload reported at check-in.",
                            description_vi="Khối lượng công việc báo cáo tại check-in."),
                    }),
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
