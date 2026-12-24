## Input Data Model Schema
```console
block_reasons
block_reason    str

course_preference_scores
score                     int64
preference_description      str

grade_levels
grade_level    str

periods
period          str
sort_order    int64

preference_scores
score                     int64
preference_description      str

room_types
room_type      str
seats_max    int64

semesters
semester                str
semester_description    str

subjects
subject     str
is_core    bool

wishes
wish_priority         int64
wish_description        str
weight                int64
wish_probability    float64

courses
course                     str
subject                    str
is_repeatable             bool
grade_level                str
same_grade_only           bool
room_type                  str
sections_min             int64
sections_expected        int64
sections_max             int64
semester                   str
link_across_semesters      str

rooms
room         str
room_type    str

students
student_id     str
grade_level    str

course_offerings
offering_id              int64
course                     str
semester                   str
subject                    str
is_repeatable             bool
grade_level                str
same_grade_only           bool
room_type                  str
sections_min             int64
sections_expected        int64
sections_max             int64
link_across_semesters      str
offering_label             str

room_unavailability
room        str
semester    str
day         str
period      str
reason      str

student_semester
student_id          str
semester            str
core_count        Int64
elective_count    Int64

student_wishes
student_id            str
semester              str
course                str
wish_description      str
wish_priority       int64

teachers
teacher           str
home_grade        str
home_subject      str
home_room         str
sections_max    int64

teacher_course_preferences
teacher                     str
course                      str
preference_description      str
teacher_course_score      int64

teacher_period_block_preferences
teacher                         str
semester                        str
period                          str
block_reason                    str
preference_description          str
teacher_period_block_score    int64

teacher_room_preferences
teacher                     str
course                      str
room                        str
preference_description      str
room_score                int64
```