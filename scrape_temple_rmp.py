#!/usr/bin/env python3
import argparse
import csv
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import requests

TEMPLE_BASE = "https://prd-xereg.temple.edu/StudentRegistrationSsb"
RMP_GRAPHQL = "https://www.ratemyprofessors.com/graphql"
RMP_TEMPLE_SCHOOL_ID = "U2Nob29sLTk5OQ=="  # Temple University (Philadelphia), legacyId=999


@dataclass
class TempleCourse:
    term_code: str
    term_desc: str
    subject: str
    course_number: str
    course_id: str
    course_title: str
    crn: str
    section: str
    professor_name: str
    campus: str


@dataclass
class RmpTeacher:
    id: str
    legacy_id: int
    first_name: str
    last_name: str
    department: str
    avg_rating: Optional[float]
    avg_difficulty: Optional[float]
    num_ratings: int


def request_json(
    session: requests.Session,
    url: str,
    *,
    method: str = "GET",
    params: Optional[dict] = None,
    data: Optional[dict] = None,
    json_body: Optional[dict] = None,
    timeout: int = 30,
) -> dict:
    response = session.request(
        method=method,
        url=url,
        params=params,
        data=data,
        json=json_body,
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def get_available_terms(session: requests.Session) -> List[dict]:
    return request_json(
        session,
        f"{TEMPLE_BASE}/ssb/classSearch/getTerms",
        params={"searchTerm": "", "offset": 1, "max": 50},
    )


def ensure_term_context(session: requests.Session, term_code: str) -> None:
    response = session.post(
        f"{TEMPLE_BASE}/ssb/term/search",
        params={"mode": "search"},
        data={"term": term_code},
        timeout=30,
    )
    response.raise_for_status()


def fetch_temple_subject_sections(
    session: requests.Session,
    term_code: str,
    subject: str,
    page_size: int = 100,
) -> List[TempleCourse]:
    rows: List[TempleCourse] = []
    offset = 0
    total = None

    while True:
        payload = request_json(
            session,
            f"{TEMPLE_BASE}/ssb/searchResults/searchResults",
            params={
                "txt_term": term_code,
                "txt_subject": subject,
                "pageOffset": offset,
                "pageMaxSize": page_size,
            },
        )

        sections = payload.get("data", [])
        if total is None:
            total = int(payload.get("sectionsFetchedCount", 0))

        if not sections:
            break

        for item in sections:
            faculty = item.get("faculty") or []
            professor_names = [f.get("displayName", "").strip() for f in faculty if f.get("displayName")]
            if not professor_names:
                professor_names = [""]

            for professor_name in professor_names:
                rows.append(
                    TempleCourse(
                        term_code=str(item.get("term", "")),
                        term_desc=str(item.get("termDesc", "")),
                        subject=str(item.get("subject", "")).strip(),
                        course_number=str(item.get("courseNumber", "")).strip(),
                        course_id=f"{str(item.get('subject', '')).strip()}{str(item.get('courseNumber', '')).strip()}",
                        course_title=str(item.get("courseTitle", "")).strip(),
                        crn=str(item.get("courseReferenceNumber", "")).strip(),
                        section=str(item.get("sequenceNumber", "")).strip(),
                        professor_name=professor_name,
                        campus=str(item.get("campusDescription", "")).strip(),
                    )
                )

        offset += page_size
        if total is not None and offset >= total:
            break

    return rows


def rmp_graphql(session: requests.Session, query: str, variables: dict) -> dict:
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Content-Type": "application/json",
    }
    payload = {"query": query, "variables": variables}
    response = session.post(RMP_GRAPHQL, headers=headers, json=payload, timeout=30)
    response.raise_for_status()
    data = response.json()
    if data.get("errors"):
        raise RuntimeError(f"RMP GraphQL error: {data['errors'][0].get('message', 'Unknown error')}")
    return data


def search_teacher_candidates(session: requests.Session, school_id: str, professor_name: str) -> List[RmpTeacher]:
    query = """
query NewSearchTeachersQuery($query: TeacherSearchQuery!, $first: Int) {
  newSearch {
    teachers(query: $query, first: $first) {
      resultCount
      edges {
        node {
          id
          legacyId
          firstName
          lastName
          department
          avgRating
          avgDifficulty
          numRatings
        }
      }
    }
  }
}
"""
    variables = {
        "query": {"text": professor_name, "schoolID": school_id},
        "first": 12,
    }
    data = rmp_graphql(session, query, variables)
    edges = data["data"]["newSearch"]["teachers"]["edges"]
    candidates: List[RmpTeacher] = []
    for edge in edges:
        node = edge["node"]
        candidates.append(
            RmpTeacher(
                id=node["id"],
                legacy_id=int(node["legacyId"]),
                first_name=node.get("firstName") or "",
                last_name=node.get("lastName") or "",
                department=node.get("department") or "",
                avg_rating=node.get("avgRating"),
                avg_difficulty=node.get("avgDifficulty"),
                num_ratings=int(node.get("numRatings") or 0),
            )
        )
    return candidates


def choose_best_teacher_match(professor_name: str, candidates: List[RmpTeacher]) -> Optional[RmpTeacher]:
    if not candidates:
        return None

    target_parts = [p for p in re.split(r"\s+", professor_name.strip().lower()) if p]
    target_first = target_parts[0] if target_parts else ""
    target_last = target_parts[-1] if target_parts else ""

    def score(candidate: RmpTeacher) -> Tuple[int, int, int, int]:
        c_first = candidate.first_name.lower().strip()
        c_last = candidate.last_name.lower().strip()
        dep = candidate.department.lower()

        exact_last = 1 if target_last and target_last == c_last else 0
        first_match = 1 if target_first and (c_first == target_first or c_first.startswith(target_first[:1])) else 0
        cs_dept = 1 if "computer" in dep else 0
        return (exact_last, first_match, cs_dept, candidate.num_ratings)

    return sorted(candidates, key=score, reverse=True)[0]


def fetch_teacher_ratings(session: requests.Session, teacher_id: str, sleep_seconds: float = 0.1) -> List[dict]:
    query = """
query TeacherRatings($id: ID!, $first: Int!, $after: String) {
  node(id: $id) {
    ... on Teacher {
      id
      legacyId
      avgRating
      avgDifficulty
      numRatings
      ratings(first: $first, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        edges {
          node {
            id
            class
            difficultyRating
            helpfulRating
            clarityRating
            date
          }
        }
      }
    }
  }
}
"""

    ratings: List[dict] = []
    after = None

    while True:
        variables = {"id": teacher_id, "first": 100, "after": after}
        data = rmp_graphql(session, query, variables)
        node = data["data"]["node"]
        ratings_conn = node.get("ratings", {}) if node else {}
        edges = ratings_conn.get("edges", [])

        for edge in edges:
            ratings.append(edge["node"])

        page_info = ratings_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break

        after = page_info.get("endCursor")
        time.sleep(sleep_seconds)

    return ratings


def normalize_course_code(raw: str) -> Tuple[str, str]:
    text = re.sub(r"[^A-Za-z0-9]", "", (raw or "").upper())
    letters = "".join(re.findall(r"[A-Z]+", text))
    digits = "".join(re.findall(r"\d+", text))
    return letters, digits


def course_match(temple_course_id: str, rating_class: str) -> bool:
    t_letters, t_digits = normalize_course_code(temple_course_id)
    r_letters, r_digits = normalize_course_code(rating_class)

    if not t_digits or not r_digits:
        return False
    if t_digits != r_digits:
        return False

    if not r_letters:
        return True

    aliases = {
        "CIS": {"CIS", "CS", "CSC", "COMP", "COMPSCI", "COMPUTERSCIENCE"},
        "CSC": {"CIS", "CS", "CSC", "COMP", "COMPSCI", "COMPUTERSCIENCE"},
    }
    allowed = aliases.get(t_letters, {t_letters})
    return r_letters in allowed


def write_csv(path: Path, rows: Iterable[dict], fieldnames: List[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape Temple CS courses and fuse with RateMyProfessors ratings.")
    parser.add_argument("--term", help="Temple term code (e.g. 202636). If omitted, uses latest term from Temple endpoint.")
    parser.add_argument("--subjects", default="CIS,CSC", help="Comma-separated Temple subjects (default: CIS,CSC)")
    parser.add_argument("--output-dir", default="output", help="Directory for generated CSV files")
    parser.add_argument("--school-id", default=RMP_TEMPLE_SCHOOL_ID, help="RMP school ID (default is Temple University)")
    args = parser.parse_args()

    temple_session = requests.Session()
    rmp_session = requests.Session()

    terms = get_available_terms(temple_session)
    if not terms:
        print("No Temple terms found.", file=sys.stderr)
        return 1

    term_code = args.term or str(terms[0]["code"])
    term_desc = next((t.get("description", "") for t in terms if str(t.get("code")) == term_code), "")
    subjects = [s.strip().upper() for s in args.subjects.split(",") if s.strip()]

    print(f"Using term: {term_code} {term_desc}")
    print(f"Subjects: {', '.join(subjects)}")

    ensure_term_context(temple_session, term_code)

    temple_rows: List[TempleCourse] = []
    for subject in subjects:
        subject_rows = fetch_temple_subject_sections(temple_session, term_code, subject)
        print(f"Fetched {len(subject_rows)} rows for subject {subject}")
        temple_rows.extend(subject_rows)

    temple_csv_rows = [
        {
            "term_code": row.term_code,
            "term_desc": row.term_desc,
            "subject": row.subject,
            "course_number": row.course_number,
            "course_id": row.course_id,
            "course_title": row.course_title,
            "crn": row.crn,
            "section": row.section,
            "professor_name": row.professor_name,
            "campus": row.campus,
        }
        for row in temple_rows
    ]

    output_dir = Path(args.output_dir)
    temple_csv_path = output_dir / "temple_cs_courses.csv"
    write_csv(
        temple_csv_path,
        temple_csv_rows,
        [
            "term_code",
            "term_desc",
            "subject",
            "course_number",
            "course_id",
            "course_title",
            "crn",
            "section",
            "professor_name",
            "campus",
        ],
    )

    unique_professors = sorted({r.professor_name for r in temple_rows if r.professor_name})
    print(f"Matching {len(unique_professors)} Temple instructors to RMP...")

    teacher_cache: Dict[str, Optional[RmpTeacher]] = {}
    teacher_ratings_cache: Dict[str, List[dict]] = {}

    for name in unique_professors:
        try:
            candidates = search_teacher_candidates(rmp_session, args.school_id, name)
            match = choose_best_teacher_match(name, candidates)
            teacher_cache[name] = match
            if match:
                teacher_ratings_cache[match.id] = fetch_teacher_ratings(rmp_session, match.id)
            time.sleep(0.12)
        except Exception as exc:
            print(f"Warning: failed RMP lookup for '{name}': {exc}", file=sys.stderr)
            teacher_cache[name] = None

    rmp_detail_rows: List[dict] = []
    fused_rows: List[dict] = []

    for course in temple_rows:
        teacher = teacher_cache.get(course.professor_name)
        course_difficulties: List[float] = []
        matched_review_count = 0

        if teacher:
            ratings = teacher_ratings_cache.get(teacher.id, [])
            for review in ratings:
                review_class = review.get("class") or ""
                if course_match(course.course_id, review_class):
                    difficulty = review.get("difficultyRating")
                    if isinstance(difficulty, (int, float)):
                        course_difficulties.append(float(difficulty))
                    matched_review_count += 1

                    rmp_detail_rows.append(
                        {
                            "professor_name": course.professor_name,
                            "rmp_teacher_id": teacher.id,
                            "rmp_teacher_legacy_id": teacher.legacy_id,
                            "rmp_department": teacher.department,
                            "rmp_professor_avg_rating": teacher.avg_rating,
                            "rmp_professor_avg_difficulty": teacher.avg_difficulty,
                            "term_code": course.term_code,
                            "course_id": course.course_id,
                            "course_title": course.course_title,
                            "rating_class": review_class,
                            "rating_difficulty": review.get("difficultyRating"),
                            "rating_helpful": review.get("helpfulRating"),
                            "rating_clarity": review.get("clarityRating"),
                            "rating_date": review.get("date"),
                        }
                    )

        fused_rows.append(
            {
                "term_code": course.term_code,
                "term_desc": course.term_desc,
                "course_id": course.course_id,
                "course_title": course.course_title,
                "crn": course.crn,
                "section": course.section,
                "professor_name": course.professor_name,
                "rmp_teacher_id": teacher.id if teacher else "",
                "rmp_department": teacher.department if teacher else "",
                "professor_rating": teacher.avg_rating if teacher else "",
                "professor_avg_difficulty": teacher.avg_difficulty if teacher else "",
                "course_difficulty_from_ratings": round(sum(course_difficulties) / len(course_difficulties), 3)
                if course_difficulties
                else "",
                "course_rating_count": matched_review_count,
                "campus": course.campus,
            }
        )

    rmp_csv_path = output_dir / "rmp_prof_course_ratings.csv"
    write_csv(
        rmp_csv_path,
        rmp_detail_rows,
        [
            "professor_name",
            "rmp_teacher_id",
            "rmp_teacher_legacy_id",
            "rmp_department",
            "rmp_professor_avg_rating",
            "rmp_professor_avg_difficulty",
            "term_code",
            "course_id",
            "course_title",
            "rating_class",
            "rating_difficulty",
            "rating_helpful",
            "rating_clarity",
            "rating_date",
        ],
    )

    fused_csv_path = output_dir / "temple_rmp_fused.csv"
    write_csv(
        fused_csv_path,
        fused_rows,
        [
            "term_code",
            "term_desc",
            "course_id",
            "course_title",
            "crn",
            "section",
            "professor_name",
            "rmp_teacher_id",
            "rmp_department",
            "professor_rating",
            "professor_avg_difficulty",
            "course_difficulty_from_ratings",
            "course_rating_count",
            "campus",
        ],
    )

    print(f"Wrote: {temple_csv_path}")
    print(f"Wrote: {rmp_csv_path}")
    print(f"Wrote: {fused_csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
