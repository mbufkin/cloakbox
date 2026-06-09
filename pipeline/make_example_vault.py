#!/usr/bin/env python3
"""
Generate a SYNTHETIC example vault so you can run the whole Cloakbox pipeline
end-to-end with zero real data.

It writes `data/vault.duckdb` with a small, education-flavored schema (students,
teachers, courses, enrollments, assessments). Every name, email, and id is
randomly generated — there is no real person in here. This is what the default
`cloakbox_config.py` rules are written against.

Usage:
  python3 make_example_vault.py            # ~400 students, deterministic (seed=42)
  python3 make_example_vault.py --students 2000 --seed 7

Best practice: keep example/synthetic data generation in the repo (not the real
data). It lets contributors and CI exercise the full pipeline safely.
"""

import argparse
import os
import random

import duckdb

import cloakbox_config as cfg

FIRST = ["Avery", "Bao", "Carlos", "Dana", "Elena", "Femi", "Grace", "Hassan",
         "Ivy", "Jamal", "Kira", "Liam", "Mei", "Noah", "Omar", "Priya",
         "Quinn", "Rosa", "Sven", "Tara", "Uma", "Victor", "Wei", "Xochitl",
         "Yara", "Zane"]
LAST = ["Adams", "Bryant", "Chen", "Diaz", "Evans", "Flores", "Gupta", "Hughes",
        "Ito", "Jensen", "Khan", "Lopez", "Mensah", "Nguyen", "Ortiz", "Patel",
        "Reyes", "Singh", "Tran", "Vargas", "Wong", "Young"]
CAMPUSES = ["North HS", "South HS", "East HS", "West HS", "Central HS"]
SUBJECTS = ["Computer Science", "Health Science", "Business", "Engineering", "Welding"]
DEPARTMENTS = ["CTE", "STEM", "Humanities"]
TERMS = ["Fall", "Spring"]
GRADES = ["A", "B", "C", "D", "F"]


def name(rng):
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def email(full_name, rng):
    base = full_name.lower().replace(" ", ".")
    return f"{base}{rng.randint(1, 99)}@example.org"


def main():
    ap = argparse.ArgumentParser(description="Generate a synthetic example vault")
    ap.add_argument("--students", type=int, default=400)
    ap.add_argument("--teachers", type=int, default=30)
    ap.add_argument("--courses", type=int, default=20)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    vault_path = os.path.abspath(cfg.VAULT_PATH)
    os.makedirs(os.path.dirname(vault_path), exist_ok=True)
    if os.path.exists(vault_path):
        os.remove(vault_path)

    con = duckdb.connect(vault_path)

    # --- students -----------------------------------------------------------
    students = []
    for sid in range(1000, 1000 + args.students):
        nm = name(rng)
        students.append((
            sid, nm, email(nm, rng),
            rng.randint(9, 12), rng.choice(CAMPUSES), round(rng.uniform(1.5, 4.0), 2),
        ))
    con.execute(
        "CREATE TABLE students (student_id INTEGER, student_name VARCHAR, email VARCHAR, "
        "grade_level INTEGER, campus VARCHAR, gpa DOUBLE)"
    )
    con.executemany("INSERT INTO students VALUES (?,?,?,?,?,?)", students)

    # --- teachers -----------------------------------------------------------
    teachers = []
    for tid in range(500, 500 + args.teachers):
        nm = name(rng)
        teachers.append((
            tid, nm, email(nm, rng), rng.choice(DEPARTMENTS), rng.choice(CAMPUSES),
        ))
    con.execute(
        "CREATE TABLE teachers (teacher_id INTEGER, teacher_name VARCHAR, email VARCHAR, "
        "department VARCHAR, campus VARCHAR)"
    )
    con.executemany("INSERT INTO teachers VALUES (?,?,?,?,?)", teachers)

    # --- courses ------------------------------------------------------------
    courses = []
    for i in range(args.courses):
        cid = f"C{i:04d}"
        courses.append((cid, f"{rng.choice(SUBJECTS)} {rng.randint(1,4)}",
                        rng.choice(SUBJECTS), rng.choice([0, 1, 2])))
    con.execute(
        "CREATE TABLE courses (course_id VARCHAR, course_name VARCHAR, "
        "subject VARCHAR, credits INTEGER)"
    )
    con.executemany("INSERT INTO courses VALUES (?,?,?,?)", courses)

    # --- enrollments + assessments -----------------------------------------
    # Note: enrollments carries teacher_name (denormalized) on purpose so the
    # equivalence check can prove a name-labelled report relabels 1-to-1.
    enrollments, assessments = [], []
    teacher_ids = [t[0] for t in teachers]
    teacher_name_by_id = {t[0]: t[1] for t in teachers}
    course_ids = [c[0] for c in courses]
    for (sid, _nm, _em, _gl, campus, _gpa) in students:
        for _ in range(rng.randint(2, 5)):
            cid = rng.choice(course_ids)
            tid = rng.choice(teacher_ids)
            enrollments.append((sid, cid, tid, teacher_name_by_id[tid],
                                rng.choice(TERMS), rng.choice(GRADES), campus))
            score = rng.randint(40, 100)
            assessments.append((sid, cid, score, score >= 70))
    con.execute(
        "CREATE TABLE enrollments (student_id INTEGER, course_id VARCHAR, teacher_id INTEGER, "
        "teacher_name VARCHAR, term VARCHAR, grade VARCHAR, campus VARCHAR)"
    )
    con.executemany("INSERT INTO enrollments VALUES (?,?,?,?,?,?,?)", enrollments)
    con.execute(
        "CREATE TABLE assessments (student_id INTEGER, course_id VARCHAR, "
        "score INTEGER, passed BOOLEAN)"
    )
    con.executemany("INSERT INTO assessments VALUES (?,?,?,?)", assessments)

    con.close()

    print(f"Wrote synthetic vault -> {vault_path}")
    print(f"  students={len(students)}  teachers={len(teachers)}  courses={len(courses)}")
    print(f"  enrollments={len(enrollments)}  assessments={len(assessments)}")
    print("\nNext:")
    print("  python3 build_cloakbox.py init")
    print("  python3 build_cloakbox.py build")
    print("  python3 build_cloakbox.py validate")
    print("  python3 equivalence_check.py")


if __name__ == "__main__":
    main()
