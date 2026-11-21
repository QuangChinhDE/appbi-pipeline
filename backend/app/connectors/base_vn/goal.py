"""Base Goal 1.0: OKR/KPI cycles, goals, targets, key results and check-ins.

`POST https://goal.<domain>/extapi/v1/...`, form body, `access_token_v2`.
Measured 2026-11-21 against basevn.tech:

* `cycle/list` returns every cycle (127) in one response, no paging.
* Everything else is per cycle, addressed by the cycle's `path` (not id).
* `cycle/get.full` returns the cycle with `goals` and `targets`. Goals are cut
  at 1000 unless `limit` is sent; `limit=100000` returned 2018 goals, the
  whole of the largest cycle (ids 7148..9180), and the same with 3000.
  Targets stay at 1000 whatever is sent -- a known ceiling, see the stream
  note.
* `cycle/krs` and `cycle/checkins` page by `page` from 1 (page 0 repeats
  page 1), 20 rows a page, newest id first. `limit`, `num_per_page` and
  `per_page` are all ignored, so no size is sent and paging stops on an empty
  page.
* `cycle/reviews` is not offered: it answers the cycle's key results (same
  ids, `type: keyresults`), not reviews, so it would duplicate `kr`.
* No endpoint filters by update time, so every stream is full refresh.
* `access_token` is refused (`access_token_invalid_2`); `access_token_v2`
  works, as on the other extapi/v1 applications.
"""

from __future__ import annotations

from ._shared import BaseConnector, Parent, Stream

_BY_CYCLE = Parent("cycle", inject="path", parent_key="path")


def _paged(name: str, path: str, note: str) -> Stream:
    return Stream(
        name=name, path=path, collection=(name + "s",), parent=_BY_CYCLE,
        page_size_field=None, first_page=1, note=note,
        fields={"cycle_id": "string", "since": "string", "last_update": "string"},
    )


GOAL = BaseConnector(
    app="goal",
    title="Base Goal",
    summary="OKR and KPI cycles, goals, targets, key results and check-ins from Base Goal.",
    summary_vi="Chu kỳ OKR/KPI, mục tiêu, chỉ tiêu, kết quả then chốt và check-in từ Base Goal.",
    url_base="https://goal.{domain}/extapi/v1/",
    docs_url="https://data-service-api.vercel.app/",
    streams=(
        Stream(
            name="cycle", path="cycle/list", collection=("cycles",),
            paginate=False,
            fields={"path": "string", "name": "string", "metatype": "string",
                    "year": "string", "start_time": "string", "end_time": "string"},
            note="Every goal cycle (monthly, quarterly, yearly).",
        ),
        Stream(
            name="goal", path="cycle/get.full", collection=("goals",),
            parent=_BY_CYCLE, paginate=False, body={"limit": "100000"},
            fields={"cycle_id": "string", "target_id": "string", "user_id": "string",
                    "name": "string", "since": "string", "last_update": "string"},
            note="Goals of each cycle. `limit` lifts the default cut of 1000.",
        ),
        Stream(
            name="target", path="cycle/get.full", collection=("targets",),
            parent=_BY_CYCLE, paginate=False,
            fields={"cycle_id": "string", "parent_id": "string", "name": "string",
                    "since": "string", "last_update": "string"},
            note="Company, department and team targets of each cycle. The API "
                 "returns at most 1000 per cycle and offers no way past that.",
        ),
        _paged("kr", "cycle/krs", "Key results of each cycle."),
        _paged("checkin", "cycle/checkins", "Check-ins of each cycle."),
    ),
)
