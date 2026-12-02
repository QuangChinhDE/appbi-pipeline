"""HRM and Hiring — the two largest Base applications.

HRM is 25 streams and mostly flat: one endpoint per entity, all under the same
host. Hiring is smaller but almost entirely parent/child.
"""

from __future__ import annotations

from ._shared import BaseConnector, FieldDoc, Incremental, Parent, Stream


def _hrm(name: str, path: str, collection: str, *, incremental: bool = True,
         paginate: bool = True, fields: dict[str, str] | None = None,
         field_docs: dict[str, FieldDoc] | None = None,
         note: str = "") -> Stream:
    """Every HRM stream has the same shape, so say it once."""
    return Stream(
        name=name, path=path, collection=(collection,),
        primary_key=("id",),
        incremental=Incremental() if incremental else None,
        paginate=paginate, fields=fields or {}, field_docs=field_docs or {},
        note=note,
    )


# ── HRM ──────────────────────────────────────────────────────────────────────
#
# Two things changed for every stream here.
#
# **The path is fixed; only the domain is configurable.** The old manifest built
# its URL from `https://hrm.{{ config['domain'] }}/extapi/{{ config['version'] }}`
# -- two required fields with no defaults, one of them an API version nobody
# should have to know. `version` is gone: `extapi/v1` is what these streams are
# written against, and letting a workspace change it only lets them point at an
# API the streams do not match.
#
# `domain` stayed, and it had to: `base.vn` and `base.com.vn` are separate
# installations with separate accounts, and only the customer knows which they
# are on. It defaults to `base.vn`, and every connector takes it the same way.
#
# **Pagination.** The old manifest paginated 8 of 25 streams. `employee/list`,
# `contract/list`, `insurance/list` and the rest were read as a single request
# and silently truncated at whatever Base returns by default — which for an
# account of any size means missing employees, with no error. Pagination is on
# by default here; the handful of genuinely small enumerations opt out.

HRM = BaseConnector(
    app="hrm",
    title="Base HRM",
    summary="Staff and everything the HR system records about them: contracts, insurance, positions, awards, career history, pay.",
    summary_vi="Nhân sự và mọi thứ hệ thống HR ghi nhận: hợp đồng, bảo hiểm, vị trí, khen thưởng, quá trình công tác, lương.",
    url_base="https://hrm.{domain}/extapi/v1/",
    docs_url="https://documenter.getpostman.com/view/30137628/2sB3HoneRk",
    streams=(
        # People and the structures they sit in.
        _hrm("employee", "employee/list", "employees",
             fields={"name": "string", "email": "string", "username": "string",
                     "office_id": "string", "team_id": "string"},
             field_docs={
                 "first_name": FieldDoc(
                     description="The employee's given name.",
                     description_vi="Tên của nhân viên."),
                 "last_name": FieldDoc(
                     description="The employee's family name.",
                     description_vi="Họ của nhân viên."),
                 "title": FieldDoc(
                     description="The employee's job title.",
                     description_vi="Chức danh công việc của nhân viên."),
                 "gender": FieldDoc(
                     description="The employee's gender.",
                     description_vi="Giới tính của nhân viên."),
                 "dob_day": FieldDoc(
                     description="Day of the month of the employee's date of birth.",
                     description_vi="Ngày trong tháng của ngày sinh nhân viên."),
                 "dob_month": FieldDoc(
                     description="Month of the employee's date of birth.",
                     description_vi="Tháng sinh của nhân viên."),
                 "dob_year": FieldDoc(
                     description="Year of the employee's date of birth.",
                     description_vi="Năm sinh của nhân viên."),
                 "office_id": FieldDoc(
                     description="Id of the office the employee belongs to.",
                     description_vi="Id văn phòng mà nhân viên thuộc về."),
                 "team_id": FieldDoc(
                     description="Id of the team the employee belongs to.",
                     description_vi="Id nhóm/phòng ban mà nhân viên thuộc về."),
                 "area_id": FieldDoc(
                     description="Id of the work area the employee belongs to.",
                     description_vi="Id khu vực làm việc mà nhân viên thuộc về."),
                 "position_id": FieldDoc(
                     description="Id of the employee's position.",
                     description_vi="Id vị trí/chức vụ của nhân viên."),
                 "employee_type_id": FieldDoc(
                     description="Id of the employee's employment type.",
                     description_vi="Id loại hình lao động của nhân viên."),
                 "start_date": FieldDoc(
                     description="The date the employee started.",
                     description_vi="Ngày nhân viên bắt đầu làm việc."),
                 "official_start_date": FieldDoc(
                     description="The date the employee became official (ended probation).",
                     description_vi="Ngày nhân viên trở thành chính thức (hết thử việc)."),
                 "terminated_date": FieldDoc(
                     description="The date the employee was terminated, if any.",
                     description_vi="Ngày nhân viên nghỉ việc, nếu có."),
                 "is_terminated": FieldDoc(
                     description="Whether the employee has been terminated.",
                     description_vi="Nhân viên đã nghỉ việc hay chưa."),
                 "is_primary": FieldDoc(
                     description="Whether this is the employee's primary record.",
                     description_vi="Đây có phải là bản ghi chính của nhân viên hay không."),
                 "basic_salary": FieldDoc(
                     description="The employee's basic salary.",
                     description_vi="Lương cơ bản của nhân viên."),
                 "salary": FieldDoc(
                     description="The employee's salary.",
                     description_vi="Lương của nhân viên."),
                 "tax_id": FieldDoc(
                     description="Id of the employee's tax record.",
                     description_vi="Id bản ghi thuế của nhân viên."),
                 "insurance_id": FieldDoc(
                     description="Id of the employee's insurance record.",
                     description_vi="Id bản ghi bảo hiểm của nhân viên."),
                 "payroll_policy_id": FieldDoc(
                     description="Id of the payroll policy applied to the employee.",
                     description_vi="Id chính sách tính lương áp dụng cho nhân viên."),
                 "timesheet_id": FieldDoc(
                     description="Id of the employee's timesheet configuration.",
                     description_vi="Id cấu hình bảng chấm công của nhân viên."),
                 "bank": FieldDoc(
                     description="The employee's bank account details.",
                     description_vi="Thông tin tài khoản ngân hàng của nhân viên."),
             },
             note="The fact table of the whole application. Was unpaginated, "
                  "so any account past Base's default page size lost people."),
        _hrm("office", "office/list", "offices", fields={"name": "string"}),
        _hrm("team", "team/list", "teams", fields={"name": "string"}),
        _hrm("area", "area/list", "areas", fields={"name": "string"}),
        _hrm("position", "position/list", "positions", fields={"name": "string"}),
        _hrm("position_type", "position/types", "types", fields={"name": "string"}),

        # Employment terms.
        _hrm("contract", "contract/list", "contracts",
             fields={"employee_id": "string", "type_id": "string"}),
        _hrm("contract_type", "contract/types", "types",
             incremental=False, paginate=False, fields={"name": "string"},
             note="A short fixed enumeration."),
        _hrm("employee_type", "employee/types", "types", fields={"name": "string"}),
        _hrm("insurance", "insurance/list", "insurances",
             fields={"employee_id": "string"}),
        _hrm("tax", "tax/list", "taxes", fields={"employee_id": "string"}),

        # Per-employee detail.
        _hrm("employee_work", "employee/works", "works",
             fields={"employee_id": "string"}),
        _hrm("employee_legal", "employee/legals", "legals",
             fields={"employee_id": "string"},
             note="The old manifest paginated this one but gave it no cursor; "
                  "it now has both."),
        _hrm("employee_relation", "employee/relations", "relations",
             fields={"employee_id": "string"}),
        _hrm("employee_education", "employee/educations", "educations",
             fields={"employee_id": "string"}),
        _hrm("career_record", "career/records", "records",
             fields={"employee_id": "string"}),

        # Recognition.
        _hrm("merit_record", "merit/records", "records",
             fields={"employee_id": "string"}),
        _hrm("merit_award", "merit/awards", "awards", fields={"name": "string"}),
        _hrm("merit_cert", "merit/certs", "certs", fields={"name": "string"}),
        _hrm("merit_rule", "merit/rules", "rules", fields={"name": "string"}),
        _hrm("merit_type", "merit/types", "types",
             incremental=False, paginate=False, fields={"name": "string"}),
        _hrm("merit_template", "merit/templates", "templates",
             incremental=False, paginate=False, fields={"name": "string"}),

        # Time and pay, as HRM sees them.
        _hrm("timesheet", "timesheet/list", "timesheets",
             incremental=False,
             fields={"employee_id": "string"},
             note="No cursor: the old manifest had none either, and Base "
                  "documents no `updated_from` here. Paginated now, which it "
                  "was not -- a timesheet list is one of the largest tables "
                  "in the application."),
        _hrm("payroll_cycle", "payroll/cycles", "cycles", fields={"name": "string"}),
        _hrm("payroll_record", "payroll/records", "records",
             fields={"employee_id": "string", "cycle_id": "string"}),
    ),
)


# ── Hiring ───────────────────────────────────────────────────────────────────

HIRING = BaseConnector(
    app="hiring",
    title="Base E-Hiring",
    summary="Job openings, candidates, and the interview process.",
    summary_vi="Vị trí tuyển dụng, ứng viên, và quá trình phỏng vấn.",
    url_base="https://hiring.{domain}/publicapi/v2/",
    docs_url="https://documenter.getpostman.com/view/30137628/2sAYdipA2D",
    streams=(
        Stream(
            name="opening", path="opening/list", collection=("openings",),
            page_size_field="num_per_page",
            fields={"name": "string", "dept_id": "string"},
            note="Job openings. Parent of candidates and stages.",
        ),
        Stream(
            name="pool", path="pool/list", collection=("pools",),
            paginate=False, fields={"name": "string"},
            note="Talent pools. Parent of contacts.",
        ),
        Stream(
            name="dept", path="system/depts", collection=("depts",),
            paginate=False, fields={"name": "string"},
        ),
        Stream(
            name="office", path="system/offices", collection=("depts",),
            paginate=False, fields={"name": "string"},
            note="Offices come back under a `depts` key -- Base reuses the "
                 "envelope. Kept as the old manifest had it, because that is "
                 "what the endpoint actually returns.",
        ),
        Stream(
            name="candidate", path="candidate/list", collection=("candidates",),
            parent=Parent(stream="opening", inject="opening_id"),
            page_size_field="num_per_page",
            fields={"name": "string", "email": "string",
                    "opening_id": "string", "stage_id": "string"},
            note="The fact table, read per opening.",
        ),
        Stream(
            name="stage", path="stage/list", collection=("stages",),
            parent=Parent(stream="opening", inject="opening_id"),
            page_size_field="num_per_page",
            fields={"name": "string", "opening_id": "string"},
            note="Pipeline stages, per opening.",
        ),
        Stream(
            name="contact", path="contact/list", collection=("contacts",),
            parent=Parent(stream="pool", inject="pool_id"),
            page_size_field="num_per_page",
            fields={"name": "string", "email": "string", "pool_id": "string"},
            note="Contacts, per talent pool.",
        ),
        Stream(
            name="interview", path="interview/list", collection=("interviews",),
            page_size_field="num_per_page",
            fields={"candidate_id": "string", "opening_id": "string"},
            note="Interviews are listed account-wide rather than per opening, "
                 "so this is one crawl instead of one call per opening.",
        ),
    ),
)
