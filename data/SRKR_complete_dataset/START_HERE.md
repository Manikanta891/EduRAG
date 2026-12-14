# Complete SRKR test dataset

FICTIONAL SRKR TEST DATA. Created for EduRAG development. These schedules, people and rules are synthetic.

This pack contains 120 students in CSE and ECE, Semester 5. Each department has Sections A and B with 30 students each. It includes 24 faculty, 18 courses, three versions of all four class timetables, and three versions of the Semester Exam timetable and seating for each department.

TEST_QUESTIONS.csv contains 60 questions with expected facts, source files and the required publication version.

## Counts you can inspect

- 120 student profiles and 24 faculty profiles.
- 120 weekly class-period rows, 30 per section, across Monday–Friday.
- 48 baseline exam papers across Mid 1, Mid 2, Lab Internal, Lab External and Semester Exam.
- 2,880 baseline seat assignments, with all 60 students in each department assigned to every paper in that department.
- 60 dated circulars covering September, October and November 2026.
- 18 substantial R23 syllabi, 18 practice documents, 12 policies and two services directories.
- 24 baseline schedule upload files and 16 revision files. Each CSV has one department, semester and section or exam cycle.

The row totals describe the baseline. Revision files contain complete replacement rows for their selected scope. Publishing a revision updates that scope. Reference CSVs explain course assignments, rooms and mentors. The admin upload indexes contain exact form values.

## Upload order

1. Import students.csv, then faculty.csv from 01_directories under Records.
2. Upload and publish every file in 02_baseline. Use SCHEDULE_UPLOAD_INDEX.csv for schedule type, department, semester and audience. A class file has 30 rows. A theory seating file has 360 rows. A lab seating file has 180 rows.
3. Upload the 50 text documents using 04_documents/UPLOAD_INDEX.csv for title, category, department, semester and regulation.
4. Upload the 60 circulars in index order. Set each effective date from 05_circulars/UPLOAD_INDEX.csv. Use the referenced original notice when a row supplies Supersedes_Reference.
5. Test v2 revisions before v3. Each class revision changes a room. Semester Exam v2 moves the first paper from morning to afternoon. The matching seating revision changes reporting time to 01:40 PM. Version 3 keeps those times and moves the first paper's halls to 501 and 502.

## Verify the data

Read VALIDATION_REPORT.json for actual counts, file hashes and checks. Run validate_complete_dataset.py from the same folder as this extracted dataset to check the files again using Python.

Use a disposable database for fresh import testing. Reimporting an existing roster with the same roll numbers produces duplicate-ID errors. Passwords are issued through Credentials & quotas after profile import.

## Version and date tests

Test on 24 November 2026. In baseline v1, the first Semester Exam paper starts at 09:30 AM and reports at 09:10 AM. After v2 it starts at 02:00 PM and reports at 01:40 PM. After v3 the same afternoon paper uses GCC-501/GCC-502 or ECE-501/ECE-502. Restore both the exam timetable and its matching seating version together.

Mid 1, Mid 2 and the lab assessments are historical on the as-of date. Their seating is marked ARCHIVED_PAST_CYCLE and remains visible to admins. Semester Exam seating is ACTIVE_CURRENT. The pack includes circulars dated after 24 November through the end of that month for date-related testing.

Example students are 24B91A05U0 (CSE A), 24B91A05X0 (CSE B), 24B91A04U0 (ECE A) and 24B91A04X0 (ECE B). Ask for a professor's room and consultation hours, a syllabus unit, the library renewal rule, the next exam seat, a class room after a revision, or a section-specific notice.

This dataset has no marks, payment transactions or attendance ledgers because the current admin importer has no upload workflow for those tables. The included policies describe fictional procedures. Upload the reference CSVs only when an importer explicitly supports them.
