"""Reconcile one or all subjects using explicit legacy marks. Default to a dry run."""

import argparse
import asyncio
import json
import os
from collections import defaultdict
from datetime import date

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from app.services.attendance_daily import save_daily_summary
from app.services.attendance_ledger import counts, mark_document, mark_id


async def reconcile(db, subject, *, apply=False, repair_counters=False):
    async def inspect(session):
        course = await db.subjects.find_one({"_id": subject}, session=session)
        if not course:
            raise ValueError("Subject not found")
        roster = {s["student_id"]: s for s in course.get("students", [])}
        problems = set()
        evidence = {}
        sources = {}
        existing = set()
        legacy_rows_by_key = defaultdict(list)
        period_records = 0

        def add(student, day, present, source):
            try:
                valid = (
                    isinstance(day, str) and date.fromisoformat(day).isoformat() == day
                )
            except ValueError:
                valid = False
            if not valid or student not in roster or not isinstance(present, bool):
                problems.add(f"Unresolved record for {student} on {day} ({source})")
                return
            key = (student, day)
            if key in existing:
                # Canonical period=0 records are authoritative; never overwrite them.
                # Audit logs and legacy marked arrays may contain earlier
                # superseded state.
                if (
                    source not in ("attendance_logs", "attendance_daily.marked")
                    and evidence[key] != present
                ):
                    problems.add(f"Conflicting marks for {student} on {day}")
                return
            if key in evidence and evidence[key] != present:
                problems.add(f"Conflicting marks for {student} on {day}")
                return
            evidence[key] = present
            sources.setdefault(key, []).append(source)

        # 1. Existing attendance collection (canonical + legacy ObjectId + period > 0)
        legacy_rows = []
        async for row in db.attendance.find(
            {"$or": [{"subject_id": subject}, {"class_id": subject}]}, session=session
        ):
            student, day = row.get("student_id"), row.get("date")
            period = row.get("period", 0)
            if period != 0:
                # Never collapse period-specific records into period 0.
                period_records += 1
                continue
            if (
                row["_id"] == mark_id(subject, student, day)
                and row.get("subject_id") == subject
            ):
                add(student, day, row.get("present"), "canonical")
                existing.add((student, day))
            else:
                legacy_rows.append(row)

        for row in legacy_rows:
            student, day = row.get("student_id"), row.get("date")
            add(student, day, row.get("present"), "attendance_legacy_id")
            if student in roster and isinstance(day, str):
                legacy_rows_by_key[(student, day)].append(row)

        # 2. Embedded attendanceRecords
        for student, entry in roster.items():
            for row in entry.get("attendanceRecords", []):
                day = row.get("date")
                present = {"Present": True, "Absent": False, "Proxy": False}.get(
                    row.get("status")
                )
                add(
                    student,
                    day,
                    False if row.get("isProxy") else present,
                    "attendanceRecords",
                )

        # 3. PR #624 attendance_daily.marked arrays
        summary = await db.attendance_daily.find_one(
            {"subjectId": subject}, session=session
        )
        for day, lists in (summary or {}).get("marked", {}).items():
            p_set = set(lists.get("present", []))
            a_set = set(lists.get("absent", []))
            for sid in p_set & a_set:
                if (sid, day) not in existing:
                    problems.add(f"Contradictory marked lists for {sid} on {day}")
            for sid in p_set - a_set:
                add(sid, day, True, "attendance_daily.marked")
            for sid in a_set - p_set:
                add(sid, day, False, "attendance_daily.marked")

        # 4. Unexpired attendance_logs (respect explicit `present`; latest event wins)
        log_latest = {}
        seq = 0
        async for log in db.attendance_logs.find(
            {"subjectId": subject}, session=session
        ):
            day = log.get("date")
            for scan in log.get("students", []):
                seq += 1
                sid = scan.get("studentId")
                if sid is None:
                    continue
                if "present" in scan:
                    val = scan["present"]
                    present_val = val if isinstance(val, bool) else None
                else:
                    present_val = not bool(scan.get("isProxy"))
                order_key = (str(scan.get("scanTime") or ""), seq)
                key = (sid, day)
                if key not in log_latest or order_key > log_latest[key][0]:
                    log_latest[key] = (order_key, present_val)

        for (sid, day), (_, present_val) in log_latest.items():
            # Durable sources (canonical, legacy_id, attendanceRecords, marked) win.
            if (sid, day) in existing or (sid, day) in evidence:
                continue
            add(sid, day, present_val, "attendance_logs")

        # 5. Signed QR receipts (review only unless already backed by canonical mark)
        qr_review = []
        async for receipt in db.qr_attendance.find(
            {"course_id": str(subject)}, session=session
        ):
            student, day = receipt.get("student_id"), receipt.get("date")
            if (
                not ObjectId.is_valid(student)
                or (ObjectId(student), day) not in existing
            ):
                qr_review.append(str(receipt["_id"]))
                problems.add(f"Verify school date for QR receipt {receipt['_id']}")

        students = defaultdict(list)
        days = defaultdict(list)
        pending = []
        legacy_replace_ids = []
        source_counts = defaultdict(int)
        for (student, day), present in evidence.items():
            students[student].append(present)
            days[day].append(present)
            key = (student, day)
            if key not in existing:
                src_list = sources.get(key, ["backfill"])
                for s_name in src_list:
                    source_counts[s_name] += 1
                doc = mark_document(
                    subject, student, day, present, f"backfill:{src_list[0]}"
                )
                for old_row in legacy_rows_by_key.get(key, []):
                    legacy_replace_ids.append(old_row["_id"])
                    if "created_at" in old_row and "created_at" not in doc:
                        doc["created_at"] = old_row["created_at"]
                pending.append(doc)
            elif key in legacy_rows_by_key:
                # Exact duplicate period=0 legacy row matching canonical mark.
                for old_row in legacy_rows_by_key[key]:
                    legacy_replace_ids.append(old_row["_id"])

        daily = (summary or {}).get("daily", {})
        aggregate_only_days = []
        for day, values in daily.items():
            marks = days.get(day, [])
            if not marks:
                aggregate_only_days.append(day)
                problems.add(f"Unresolved daily summary on {day}")
                continue
            expected = counts(sum(marks), len(marks) - sum(marks))
            if any(
                values.get(k) != expected[k] for k in ("present", "absent", "total")
            ):
                problems.add(f"Unresolved daily summary on {day}")

        counter_mismatches = []
        refused_counter_repairs = []
        for student, entry in roster.items():
            marks = students[student]
            expected = counts(sum(marks), len(marks) - sum(marks))
            att = entry.get("attendance", {})
            if any(
                att.get(k, 0) != expected[k] for k in ("present", "absent", "total")
            ):
                counter_mismatches.append(str(student))
                if repair_counters:
                    refused_counter_repairs.append(str(student))
                    problems.add(
                        "Lifetime historical coverage cannot be proven without a "
                        f"completeness contract; refusing counter repair for {student}"
                    )
                else:
                    problems.add(f"History or counter mismatch for {student}")

        missing = sorted(days.keys() - daily.keys())
        report = {
            "subject": str(subject),
            "existing": len(existing),
            "period_records": period_records,
            "candidate_marks": len(pending),
            "legacy_replaced": len(legacy_replace_ids),
            "sources": dict(source_counts),
            "missing_summaries": missing,
            "aggregate_only_days": sorted(aggregate_only_days),
            "counter_mismatches": sorted(counter_mismatches),
            "refused_counter_repairs": sorted(refused_counter_repairs),
            "qr_review": sorted(qr_review),
            "conflicts": sorted(problems),
            "applied": False,
            "counters_repaired": False,
        }
        if not apply or problems or not (pending or legacy_replace_ids or missing):
            return report

        # A concurrent subject update retries the entire inspection.
        await db.subjects.update_one(
            {"_id": subject}, {"$inc": {"attendanceRevision": 1}}, session=session
        )
        if legacy_replace_ids:
            await db.attendance.delete_many(
                {"_id": {"$in": legacy_replace_ids}, "period": 0}, session=session
            )
        if pending:
            await db.attendance.insert_many(pending, session=session)
        for day in missing:
            await save_daily_summary(
                subject_id=subject,
                teacher_id=None,
                record_date=day,
                present=sum(days[day]),
                absent=len(days[day]) - sum(days[day]),
                session=session,
                database=db,
            )
        report["applied"] = True
        return report

    async with await db.client.start_session() as session:
        return await session.with_transaction(inspect)


async def reconcile_all(db, *, apply=False, repair_counters=False):
    subject_ids = [doc["_id"] async for doc in db.subjects.find({}, {"_id": 1})]
    return [
        await reconcile(db, sid, apply=apply, repair_counters=repair_counters)
        for sid in subject_ids
    ]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--subject", type=ObjectId)
    group.add_argument("--all", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--repair-counters", action="store_true")
    args = parser.parse_args()
    client = AsyncIOMotorClient(os.environ["MONGO_URI"])
    try:
        db = client[os.environ["MONGO_DB_NAME"]]
        if args.all:
            results = await reconcile_all(
                db, apply=args.apply, repair_counters=args.repair_counters
            )
            print(json.dumps(results, indent=2))
            if any(r["conflicts"] for r in results):
                raise SystemExit(2)
        else:
            result = await reconcile(
                db, args.subject, apply=args.apply, repair_counters=args.repair_counters
            )
            print(json.dumps(result, indent=2))
            if result["conflicts"]:
                raise SystemExit(2)
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
