"""Timetabling models and input adapter."""

from timetabling.construct import ConstructionResult, construct
from timetabling.evaluation import Evaluation, Violation, evaluate
from timetabling.input import TimetableInput, from_report, load_workbook
from timetabling.models import Section, Solution, StudentRequest, TeacherBlock, UnfilledPeriod
from timetabling.moves import TimetableState
from timetabling.satisfaction import ChoiceGroup, Satisfaction, SatisfactionReport, report_satisfaction
from timetabling.search import SearchConfig, SearchResult, search

__all__ = [
    "ChoiceGroup",
    "ConstructionResult",
    "Evaluation",
    "Satisfaction",
    "SatisfactionReport",
    "SearchConfig",
    "SearchResult",
    "Section",
    "Solution",
    "StudentRequest",
    "TeacherBlock",
    "TimetableInput",
    "TimetableState",
    "UnfilledPeriod",
    "Violation",
    "construct",
    "evaluate",
    "from_report",
    "load_workbook",
    "report_satisfaction",
    "search",
]
