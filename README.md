# Temple CS + RateMyProfessors CSV Fusion

This script pulls current Temple CS course sections and fuses them with RateMyProfessors data.

## Output CSVs

Running the script creates 3 files in `output/`:

- `temple_cs_courses.csv`
  - Raw Temple classes for selected term/subjects
  - Includes professor names, course IDs, CRN, section, title

- `rmp_prof_course_ratings.csv`
  - Review-level RMP rows matched to Temple professors/courses
  - Includes per-review course/class difficulty and professor rating context

- `temple_rmp_fused.csv`
  - Main fused dataset
  - Includes:
    - `professor_name`
    - `course_id`
    - `professor_rating`
    - `professor_avg_difficulty`
    - `course_difficulty_from_ratings`
    - `course_rating_count`

## Setup

```bash
python -m pip install -r requirements.txt
```

## Run

Use latest available Temple term automatically:

```bash
python scrape_temple_rmp.py
```

Specify a term (example: 2026 Fall = `202636`) and subjects:

```bash
python scrape_temple_rmp.py --term 202636 --subjects CIS,CSC
```

## Notes

- Temple term list is fetched from Temple's registration endpoint.
- Professor matching uses professor name + Temple school filter on RMP (school id 999).
- Course-level difficulty is computed from matching RMP review `class` values to Temple `course_id`.
- Because RMP class naming varies, some matches may be missing or imperfect.
