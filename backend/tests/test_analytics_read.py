"""Read projection invariants using an isolated fictional SQLite database."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from backend.app.api.routers.analytics import analytics_read
from backend.app.db.base import Base
from backend.app.db.models import ApplicationEventRecord, CompanyPetitionReportRecord, ExternalApplicationRecord, GmailMessageRecord, JobEvaluationRecord, JobMarkRecord, JobRecord

NOW = datetime(2026, 10, 26, 6, tzinfo=timezone.utc)  # Sunday 11 PM Pacific

@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def app(db, index, age=40, status="applied", company="Silverpine Labs", family="SOFTWARE_ENGINEERING"):
    stamp=NOW-timedelta(days=age)
    job=JobRecord(source="fixture", source_account="fictional", external_id=str(index), company=company, title="Fictional software role", location="US", description="Fictional application", official_url="https://silverpine.example/jobs", content_hash="fixture", first_seen_at=stamp, last_seen_at=NOW, is_active=False)
    db.add(job); db.flush()
    db.add(JobMarkRecord(job_id=job.id, applied_at=stamp, application_status=status))
    db.add(JobEvaluationRecord(job_id=job.id, eligibility_status="REJECT", role_family=family, role_priority="NORMAL", content_hash="fixture", rule_version="fixture", reasons=[], is_early_career=True, requirements_verified=True))
    db.flush()
    return f"job:{job.id}"


def outcome(db,key,kind,stamp=None,**kwargs):
    row=ApplicationEventRecord(application_key=key,kind=kind,actor="owner",reason="Fictional owner-confirmed evidence",occurred_at=stamp or NOW-timedelta(days=35),dedupe_key=f"fixture:{key}:{kind}:{db.scalar(select(func.count()).select_from(ApplicationEventRecord))}",**kwargs)
    db.add(row);db.flush();return row


def read(db,**kwargs):
    db.flush()
    return analytics_read(db,now=NOW,days="all",**{"tz":"America/Los_Angeles",**kwargs})


def test_unique_application_counts_closed_jobs_external_and_events(db):
    key=app(db,1)
    app(db,2,company="Silverpine Labs")  # Separate requisition, never fuzzy merge.
    db.add(ExternalApplicationRecord(company="External Fiction",title="Fictional",match_key="external-fiction",applied_at=NOW-timedelta(days=50),application_status="rejected"))
    outcome(db,key,"online_assessment");outcome(db,key,"online_assessment");outcome(db,key,"interview")
    d=read(db)
    assert d["total_submitted"]==d["submitted"]==3
    assert d["positive"]==d["assessments"]==d["interviews"]==1
    assert sum(d["statuses"].values())==3
    assert d["cohort"]["positive"]==1 and d["cohort"]["rejected"]==1
    assert sum(d["cohort"][key] for key in ("positive","rejected","pending","unknown"))==d["cohort"]["eligible"]
    assert d["cohort"]["rate"] is None


def test_silence_and_no_reply_are_never_rejections(db):
    app(db,1,age=300,status="ghosted");app(db,2,age=300)
    d=read(db)
    assert d["cohort"]["pending"]==2
    assert d["cohort"]["rejected"]==0
    assert not d["has_outcome_evidence"]


def test_undo_preview_untrusted_actor_receipt_and_pre_submission_excluded(db):
    key=app(db,1)
    e=outcome(db,key,"interview")
    outcome(db,key,"undo",undo_of_id=e.id)
    outcome(db,key,"application_confirmation")
    row=outcome(db,key,"online_assessment");row.actor="preview"
    outcome(db,key,"rejection",stamp=NOW-timedelta(days=60))
    d=read(db)
    assert d["positive"]==d["assessments"]==d["interviews"]==0
    assert d["cohort"]["rejected"]==0
    assert d["median_days"] is None


def test_30_day_threshold_and_disjoint_rejection_after_interview(db):
    key=app(db,1,age=30);app(db,2,age=29.999)
    outcome(db,key,"interview",stamp=NOW-timedelta(days=28))
    outcome(db,key,"rejection",stamp=NOW-timedelta(days=20))
    d=read(db)
    assert d["cohort"]["eligible"]==1
    assert d["cohort"]["positive"]==0 and d["cohort"]["rejected"]==1
    assert d["positive"]==1 and d["median_days"]==2


def test_week_is_local_monday_to_sunday_and_independent_of_selected_range(db):
    app(db,1,age=0);app(db,2,age=6);app(db,3,age=7)
    d=read(db,start=NOW.date()-timedelta(days=3))
    assert d["week"][0]["date"]=="2026-10-19"
    assert d["week"][-1]["date"]=="2026-10-25"
    assert d["week_total"]==2
    assert sum(r["count"] for r in d["week"])==2


def test_timezone_boundary_not_utc_date(db):
    key=app(db,1,age=0)
    mark=db.get(JobMarkRecord, (1, int(key.split(":")[1])));mark.applied_at=datetime(2026,10,25,1,tzinfo=timezone.utc)
    d=read(db)
    assert {r["date"]:r["count"] for r in d["daily"]}["2026-10-24"]==1
    assert d["week"][-1]["count"]==0


def test_role_and_custom_date_filter_preserve_lifetime(db):
    app(db,1,age=2,family="SOFTWARE_ENGINEERING");app(db,2,age=2,family="ML_ENGINEERING");app(db,3,age=40)
    d=read(db,family="SOFTWARE_ENGINEERING",start=NOW.date()-timedelta(days=4),end=NOW.date()-timedelta(days=1))
    assert d["submitted"]==1 and d["total_submitted"]==3
    assert d["roles"][0]["submitted"]==1
    assert d["attribution"]["resume"]==d["attribution"]["channel"]=="Not recorded"
    assert not d["attribution"]["combinations"]


def test_undated_history_in_all_time_not_chart_or_cohort(db):
    db.add(ExternalApplicationRecord(company="Fictional",title="Unknown date",match_key="unknown",applied_at=None))
    d=read(db)
    assert d["total_submitted"]==d["submitted"]==d["undated"]==1
    assert d["cohort"]["eligible"]==sum(r["count"] for r in d["daily"])==0


def report(db,company="Silverpine Labs",year="2025",approvals=12,denials=3,**kwargs):
    row=CompanyPetitionReportRecord(ace_company=company,legal_entity="Fictional Legal Entity",period=f"FY {year}",report_version=kwargs.pop("version", "fixture"),source_name="Fictional USCIS report fixture",source_uri="https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub",metric_definition="USCIS I-129 petition decisions",petition_approvals=approvals,petition_denials=denials,entity_verified=True,first_seen_at=NOW,last_checked_at=NOW,**kwargs)
    db.add(row);db.flush();return row


def test_petitions_official_only_exact_entity_revisions_and_lca_separate(db):
    app(db,1)
    report(db)
    revision=report(db,approvals=16,denials=4,version="newer");revision.last_checked_at=NOW+timedelta(seconds=1)
    lca=report(db,year="2024",approvals=300,denials=None);lca.metric_definition="DOL certified LCAs";lca.source_uri="https://www.dol.gov/agencies/eta/foreign-labor/performance"
    wrong=report(db,year="2023");wrong.source_uri="https://unverified.example/reports"
    fuzzy=report(db,company="Silverpine Labs Holdings",year="2022")
    d=read(db)
    assert len(d["annual"])==1 and d["annual"][0]["approvals"]==16
    assert d["annual"][0]["rate"]==.8
    assert len(d["reports"])==2
    assert next(r for r in d["reports"] if r["metric"]=="DOL certified LCAs")["rate"] is None
    assert all(r["name"]!="Silverpine Labs Holdings" for r in d["verified_companies"])


def test_no_report_is_not_zero_sponsorship(db):
    app(db,1)
    d=read(db)
    assert not d["annual"] and not d["reports"] and not d["verified_companies"]


def test_manual_stage_is_counted_without_invented_response_time(db):
    app(db,1,status="interviewing")
    d=read(db)
    assert d["interviews"]==d["positive"]==1
    assert d["median_days"] is None and d["timing_sample"]==0


def test_read_is_pure_and_queries_do_not_scan_discovery_evaluations(db):
    app(db,1)
    statements=[]
    def capture(conn,cursor,statement,parameters,context,executemany):statements.append(statement)
    event.listen(db.bind,"before_cursor_execute",capture)
    read(db)
    event.remove(db.bind,"before_cursor_execute",capture)
    assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
    assert all("WHERE job_evaluations.job_id IN" in s for s in statements if "FROM job_evaluations" in s)


@pytest.mark.parametrize("kwargs",[{"tz":"invalid/zone"},{"start":NOW.date()+timedelta(days=1)},{"start":NOW.date(),"end":NOW.date()-timedelta(days=2)}])
def test_bad_date_or_timezone_rejected(db,kwargs):
    with pytest.raises(HTTPException):read(db,**kwargs)


def test_manual_email_assessment_requires_confirmed_single_identity(db):
    from backend.app.db.models import GmailConnectionRecord
    key=app(db,1)
    other=app(db,2,age=150)  # Outside the selected window.
    conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
    db.add(conn);db.flush()
    message=GmailMessageRecord(connection_id=conn.id,gmail_id="fictional",received_at=NOW-timedelta(days=35),sender="fictional@example.test",subject="Fictional OA",snippet="",classification="online_assessment",decision="manual",selected_application_key=key,decision_reason="Owner confirmed",parser_version="fixture")
    db.add(message);db.flush()
    outcome(db,key,"manual_correction",gmail_message_id=message.id,new_status="screening")
    d=read(db)
    assert d["assessments"]==1
    outcome(db,other,"manual_correction",gmail_message_id=message.id,new_status="screening")
    d=read(db,start=NOW.date()-timedelta(days=90))
    assert d["assessments"]==0  # A single message never counts for two identities.


def test_company_year_is_not_aggregated_across_incomplete_legal_entities(db):
    app(db,1)
    report(db)
    incomplete=report(db,approvals=4,denials=None,version="second-entity")
    incomplete.legal_entity="Fictional Subsidiary"
    d=read(db)
    assert len(d["reports"])==2
    assert not d["annual"]


def test_inbox_deep_link_filters_before_latest_100_and_keeps_connections_private(db):
    from backend.app.api.routers.inbox import _message_rows
    from backend.app.db.models import GmailConnectionRecord
    conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
    db.add(conn);db.flush()
    for index in range(102):
        db.add(GmailMessageRecord(connection_id=conn.id,gmail_id=f"filtered-{index}",received_at=NOW-timedelta(days=index),sender="fictional@example.test",subject="Fictional message",snippet="",classification="unknown",decision="review" if index==101 else "ignored",candidate_keys=["job:1","job:2"] if index==101 else [],decision_reason="Fictional fixture",parser_version="fixture"))
    db.flush()
    assert all(row.decision=="ignored" for row in _message_rows(db,conn.id))
    assert len(_message_rows(db,conn.id,"review"))==1
    assert len(_message_rows(db,conn.id,"ambiguous"))==1
    assert not _message_rows(db,conn.id+1,"review")
    with pytest.raises(HTTPException):_message_rows(db,conn.id,"unsupported")


def test_application_drilldowns_match_chart_filters_and_remain_unique(db):
    key=app(db,1,age=40,status="screening")
    other=app(db,2,age=5,status="applied",company="Other Fiction")
    outcome(db,key,"online_assessment");outcome(db,key,"online_assessment")
    d=read(db,records=True,evidence="online_assessment",eligible=True)
    assert d["record_total"]==1 and [row["key"] for row in d["records"]]==[key]
    assert d["records"][0]["event_types"]==["online_assessment"]
    assert d["records"][0]["href"].startswith("/app/jobs/")
    assert read(db,records=True,status="applied")["records"][0]["key"]==other
    assert read(db,records=True,company="Other Fiction")["record_total"]==1
    assert read(db,records=True,limit=1,offset=1)["record_total"]==2
    assert len(read(db,records=True,limit=1,offset=1)["records"])==1
    with pytest.raises(HTTPException):read(db,records=True,status="silently_rejected")


def test_rejected_companies_lists_every_employer_once_newest_rejection_first(db):
    first=app(db,1,company="Silverpine Labs");app(db,2,company="Silverpine Labs",status="rejected")
    outcome(db,first,"rejection",stamp=NOW-timedelta(days=5))
    app(db,3,company="Northwind Robotics",status="rejected");app(db,6,company="Northwind Robotics",status="rejected")
    app(db,7,company="Northwind Robotics",status="screening")
    app(db,4,company="Bluefin Analytics")
    app(db,5,company="Aster Fiction",status="rejected")
    d=read(db)
    assert d["rejected_companies"]==[
        {"name":"Silverpine Labs","rejections":2,"applications":2,"dated":1,"roles":["Fictional software role"],"in_progress":0,
         "latest_at":(NOW-timedelta(days=5)).isoformat()},
        # Undated ones follow, most rejections first, then by name.
        {"name":"Northwind Robotics","rejections":2,"applications":3,"dated":0,"roles":["Fictional software role"],"in_progress":1,"latest_at":None},
        {"name":"Aster Fiction","rejections":1,"applications":1,"dated":0,"roles":["Fictional software role"],"in_progress":0,"latest_at":None}]
    assert d["rejection_summary"]=={"applications":5,"companies":3,"dated":1,"latest_at":(NOW-timedelta(days=5)).isoformat()}
    empty=read(db,start=NOW.date()-timedelta(days=10),end=NOW.date()-timedelta(days=1))
    assert empty["rejected_companies"]==[] and empty["rejection_summary"]["applications"]==0


def test_rejected_records_search_dates_and_link_the_email(db):
    from backend.app.db.models import GmailConnectionRecord
    early=app(db,1,company="Silverpine Labs");late=app(db,2,company="Northwind Robotics")
    db.get(JobRecord,int(late.split(":")[1])).title="Platform Engineer"
    app(db,3,company="Bluefin Analytics",status="rejected")
    conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
    db.add(conn);db.flush()
    mail=GmailMessageRecord(connection_id=conn.id,gmail_id="fictional-rejection",received_at=NOW-timedelta(days=2),sender="fixture@example.test",subject="Fictional update",snippet="",classification="rejection",decision="automatic",selected_application_key=late,decision_reason="Fictional fixture",parser_version="fixture")
    db.add(mail);db.flush()
    outcome(db,early,"rejection",stamp=NOW-timedelta(days=9))
    row=outcome(db,late,"rejection",stamp=NOW-timedelta(days=2),gmail_message_id=mail.id);row.actor="verified_automation"
    d=read(db,records=True,evidence="rejection")
    # Newest rejection first; a status without an email date comes last.
    assert [r["key"] for r in d["records"]][:2]==[late,early] and d["record_total"]==3
    assert d["records"][0]["evidence"]==[{"kind":"rejection","at":(NOW-timedelta(days=2)).isoformat(),"message_id":mail.id}]
    assert d["records"][2]["evidence"]==[{"kind":"rejection","at":None,"message_id":None}]
    found=read(db,records=True,evidence="rejection",q="  northwind   PLATFORM ")
    assert [r["key"] for r in found["records"]]==[late] and found["record_query"]=="northwind platform"
    assert read(db,records=True,evidence="rejection",q="northwind data")["record_total"]==0
    assert read(db,records=True,q=late)["record_total"]==1  # The record key is searchable too.


def test_email_outcomes_count_despite_the_inbox_audit_entry_every_email_has(db):
    # Production shape: Inbox logs "email_classified" under "email:<id>" for every
    # imported email, so that entry must not look like a second application.
    from backend.app.db.models import GmailConnectionRecord
    key=app(db,1,status="rejected");other=app(db,2,status="rejected")
    conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
    db.add(conn);db.flush()
    for target,received,decision,actor,kind in ((key,NOW-timedelta(days=3),"automatic","verified_automation","rejection"),
                                                (other,NOW-timedelta(days=2),"manual","owner","manual_correction")):
        mail=GmailMessageRecord(connection_id=conn.id,gmail_id=f"fictional-{target}",received_at=received,sender="fixture@example.test",subject="Fictional update",snippet="",classification="rejection",decision=decision,selected_application_key=target,decision_reason="Fictional fixture",parser_version="fixture")
        db.add(mail);db.flush()
        audit=outcome(db,f"email:{mail.id}","email_classified",stamp=received,gmail_message_id=mail.id);audit.actor="classifier"
        row=outcome(db,target,kind,stamp=received,gmail_message_id=mail.id,new_status="rejected");row.actor=actor
    d=read(db)
    assert d["rejection_summary"]["dated"]==2
    assert {r["latest_at"] for r in d["rejected_companies"]}=={(NOW-timedelta(days=2)).isoformat()}
    records=read(db,records=True,evidence="rejection")["records"]
    assert [r["key"] for r in records]==[other,key]
    assert all(r["evidence"][0]["message_id"] for r in records)


def test_empty_search_explains_applications_outside_rejection_date_status_and_role_filters(db):
    old = app(db, 801, age=80, company="Fictional Mac")
    recent = app(db, 802, age=3, company="Fictional Mac", family="ML_ENGINEERING")
    db.add(ExternalApplicationRecord(company="Fictional Mac", title="Fictional external role", match_key="fictional-mac", applied_at=None, application_status="screening"))
    db.flush()
    before = db.scalar(select(func.count()).select_from(ApplicationEventRecord))
    d = analytics_read(db, now=NOW, records=True, days="30", evidence="rejection", q="fictional mac", family="SOFTWARE_ENGINEERING")
    assert not d["records"] and d["record_total"] == 0
    other = d["not_listed"]
    assert other["application_total"] == 3
    by_key = {a["key"]: a for a in other["applications"]}
    assert by_key[old]["outside_range"] and not by_key[recent]["outside_range"]
    assert by_key[old]["status"] == "applied" and by_key[old]["href"].startswith("/app/jobs/")
    assert db.scalar(select(func.count()).select_from(ApplicationEventRecord)) == before


def test_empty_search_finds_stored_email_and_treats_sql_wildcards_literally(db):
    for index in range(30):
        db.add(GmailMessageRecord(connection_id=1, gmail_id=f"fictional-email-{index}", received_at=NOW,
            sender="workday@fictional.example", subject="Fictional Mac application", snippet="Fictional excerpt", classification="unclear", decision="review", candidate_keys=[], decision_reason="Fictional", parser_version="6"))
    db.flush()
    result = analytics_read(db, now=NOW, records=True, days="30", evidence="rejection", q="Fictional Mac")
    assert result["not_listed"]["email_total"] == 30 and len(result["not_listed"]["emails"]) == 25
    assert result["not_listed"]["emails"][0]["classification"] == "unclear"
    assert not analytics_read(db, now=NOW, records=True, q="%_")["not_listed"]["emails"]
    assert "not_listed" not in analytics_read(db, now=NOW, q="Fictional Mac")
    assert not analytics_read(db, now=NOW, records=True)["not_listed"]["emails"]


# Audit regressions: reproduce data crossing the real Inbox event boundary.
def email_outcome(db, key, kind="rejection", received=None, actor="verified_automation"):
    from backend.app.db.models import GmailConnectionRecord
    received=received or NOW-timedelta(days=2)
    conn=db.scalar(select(GmailConnectionRecord).limit(1))
    if conn is None:
        conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
        db.add(conn);db.flush()
    index=db.scalar(select(func.count()).select_from(GmailMessageRecord))
    message=GmailMessageRecord(connection_id=conn.id,gmail_id=f"audit-fictional-{index}",received_at=received,sender="talent@fictional.example",subject="Fictional application update",snippet="Fictional",classification=kind,decision="automatic" if actor=="verified_automation" else "manual",selected_application_key=key,candidate_keys=[key],decision_reason="Fictional confirmed evidence",parser_version="6")
    db.add(message);db.flush()
    outcome(db,key,kind,stamp=received,gmail_message_id=message.id).actor=actor
    # The audit entry present on real ingestion must not create a second identity.
    outcome(db,f"email:{message.id}","email_classified",stamp=received,gmail_message_id=message.id).actor="classifier"
    return message


def test_confirmed_email_within_inbox_marking_grace_keeps_link_but_has_no_invented_response_time(db):
    key=app(db,901,age=40,status="rejected")
    received=NOW-timedelta(days=40,hours=2)
    mail=email_outcome(db,key,received=received)
    d=read(db,records=True)
    assert d["records"][0]["evidence"][0]["message_id"]==mail.id
    assert d["records"][0]["evidence"][0]["at"]==received.isoformat()
    assert d["rejection_summary"]["dated"]==1
    assert d["median_days"] is None and d["timing_sample"]==0
    assert read(db,records=True,timed=True)["record_total"]==0


def test_email_more_than_one_day_before_submission_stays_excluded_and_is_accounted_for(db):
    key=app(db,902,age=40,status="rejected")
    email_outcome(db,key,received=NOW-timedelta(days=42))
    d=read(db,records=True)
    assert d["rejection_summary"]["dated"]==0
    assert d["records"][0]["evidence"][0]["message_id"] is None
    assert d["inbox_audit"]["excluded_events"]["before_application_window"]==1


def test_repeated_outcomes_show_latest_company_and_email_without_changing_first_response_timing(db):
    key=app(db,903,age=40,status="rejected")
    email_outcome(db,key,received=NOW-timedelta(days=35))
    latest=email_outcome(db,key,received=NOW-timedelta(days=2))
    d=read(db,records=True)
    assert d["companies"][0]["latest_at"]==(NOW-timedelta(days=2)).isoformat()
    assert d["rejected_companies"][0]["latest_at"]==(NOW-timedelta(days=2)).isoformat()
    assert d["records"][0]["evidence"][0]["message_id"]==latest.id
    assert d["median_days"]==5 and d["evidence"]["rejected"]==1


def test_later_positive_outcome_controls_cohort_after_a_reconsidered_rejection(db):
    key=app(db,904,age=40,status="offer")
    email_outcome(db,key,received=NOW-timedelta(days=35))
    email_outcome(db,key,kind="offer",received=NOW-timedelta(days=2),actor="owner")
    d=read(db)
    assert d["cohort"]["positive"]==1 and d["cohort"]["rejected"]==0
    assert d["evidence"]["rejected"]==d["evidence"]["positive"]==1  # History retains both.


def test_deferred_mail_is_visible_in_analytics_pending_total(db):
    from backend.app.db.models import GmailConnectionRecord
    conn=GmailConnectionRecord(owner_id=1,email="fictional@example.test",encrypted_refresh_token=b"",scope="gmail.readonly",state="disconnected")
    db.add(conn);db.flush()
    db.add(GmailMessageRecord(connection_id=conn.id,gmail_id="deferred-fictional",received_at=NOW,sender="talent@fictional.example",subject="Application message",snippet="Fictional",classification="unclear",decision="deferred",candidate_keys=[],decision_reason="Owner deferred",parser_version="6"))
    d=read(db)
    assert d["review"]["deferred"]==1
    assert d["inbox_audit"]["pending_messages"]==1


def test_undated_current_rejection_remains_authoritative_over_an_older_positive(db):
    key=app(db,905,status="rejected")
    email_outcome(db,key,kind="interview",received=NOW-timedelta(days=30))
    d=read(db)
    assert d["cohort"]["rejected"]==1 and d["cohort"]["positive"]==0
    assert d["median_days"]==10


def test_real_inbox_ingest_undo_and_reassignment_reconcile_to_exactly_one_application(db, monkeypatch):
    from types import SimpleNamespace
    from backend.app.api.routers import inbox
    from backend.app.auth.guard import Principal
    from backend.app.config import get_settings
    from backend.app.db.models import GmailConnectionRecord
    from backend.tests.test_inbox_persistence import message
    monkeypatch.setenv("GMAIL_AUTO_REJECTIONS","true");get_settings.cache_clear()
    first=app(db,906);second=app(db,907,company="Other Fictional Labs")
    conn=GmailConnectionRecord(owner_id=1,email="owner-fixture@example.test",encrypted_refresh_token=b"fictional",scope="gmail.readonly",state="ready")
    db.add(conn);db.flush()
    body=message("pipeline-fictional","We have decided to move forward with other candidates for this role.",received_at=NOW-timedelta(days=2))
    assert inbox._ingest(db,conn,body,inbox._identities(db),preview=True)=="automatic"
    db.commit()
    d=read(db,records=True,evidence="rejection")
    assert d["record_total"]==1 and d["records"][0]["key"]==first
    assert d["records"][0]["evidence"][0]["message_id"] is not None
    request=SimpleNamespace(state=SimpleNamespace(principal=Principal(kind="session",user=SimpleNamespace(id=1))))
    event=db.scalar(select(ApplicationEventRecord).where(ApplicationEventRecord.kind=="rejection"))
    inbox.undo(event.id,request,db)
    assert read(db)["evidence"]["rejected"]==0
    mail=db.scalar(select(GmailMessageRecord).where(GmailMessageRecord.gmail_id=="pipeline-fictional"))
    inbox.review(inbox.ManualDecision(message_id=mail.id,application_key=second,status="rejected",expected_status="applied",confirmed=True,kind="rejection"),request,db)
    d=read(db,records=True,evidence="rejection")
    assert d["record_total"]==1 and d["records"][0]["key"]==second
    assert d["records"][0]["evidence"][0]["message_id"]==mail.id
    get_settings.cache_clear()


def test_aggregate_audit_is_select_only_and_cannot_certify_mailbox_coverage(db):
    import json
    from backend.scripts.inbox_analytics_audit import audit
    key=app(db,908,status="rejected")
    mail=email_outcome(db,key)
    db.flush()
    statements=[]
    def capture(conn,cursor,statement,parameters,context,executemany):statements.append(statement)
    event.listen(db.bind,"before_cursor_execute",capture)
    result=audit(db,now=NOW)
    event.remove(db.bind,"before_cursor_execute",capture)
    assert result["projection_checks_pass"] and not result["mailbox_coverage_certified"]
    assert result["recorded_message_reconciliation"]=={"counted_with_email_link":1}
    assert result["recorded_events_need_review"]==0 and result["orphan_active_outcome_events"]==0
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    serialized=json.dumps(result)
    for private in [mail.sender,mail.subject,"Silverpine Labs",key]:assert private not in serialized


def test_aggregate_audit_does_not_call_owner_filed_outcome_wording_a_missing_outcome(db):
    from backend.scripts.inbox_analytics_audit import audit
    key=app(db,909)
    mail=email_outcome(db,key,kind="interview")
    mail.decision="receipt";mail.decision_reason="You marked it an application receipt"
    db.flush()
    result=audit(db,now=NOW)
    assert result["owner_filed_outcome_worded_emails"]==1
    assert result["recorded_messages"]==0
    assert result["ranges"]["all"]["interviews"]==0



def test_default_analytics_covers_all_history_including_undated_external_records(db):
    app(db,910,age=2000)
    app(db,911,age=10)
    db.add(ExternalApplicationRecord(company="Undated Fiction",title="Fictional",match_key="undated-default",application_status="applied"))
    db.flush()
    d=analytics_read(db,now=NOW,records=True)
    assert d["days"]=="all" and d["submitted"]==d["record_total"]==3
    assert d["undated"]==1
    assert analytics_read(db,now=NOW,days="30")["submitted"]==1



def test_explicit_date_range_still_excludes_undated_records_after_all_time_becomes_default(db):
    app(db,912,age=10)
    db.add(ExternalApplicationRecord(company="Undated Range Fiction",title="Fictional",match_key="undated-range",application_status="applied"))
    db.flush()
    d=analytics_read(db,now=NOW,start=(NOW-timedelta(days=30)).date(),end=NOW.date())
    assert d["submitted"]==1 and d["undated"]==1 and d["days"]=="custom"
