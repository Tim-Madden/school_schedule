"""Timetabling models and input adapter."""

from timetabling.construct import ConstructionResult, construct
from timetabling.evaluation import Evaluation, RequirementSummary, Violation, evaluate
from timetabling.input import TimetableInput, from_report, load_workbook
from timetabling.models import Section, Solution, StudentRequest, TeacherBlock, UnfilledPeriod
from timetabling.moves import TimetableState
from timetabling.satisfaction import ChoiceGroup, Satisfaction, SatisfactionReport, report_satisfaction
from timetabling.search import SearchConfig, SearchResult, search
from timetabling.solve import SolveConfig, SolveResult, SolveTimings, solve

__all__ = [
    "ChoiceGroup",
    "ConstructionResult",
    "Evaluation",
    "RequirementSummary",
    "Satisfaction",
    "SatisfactionReport",
    "SearchConfig",
    "SearchResult",
    "Section",
    "Solution",
    "SolveConfig",
    "SolveResult",
    "SolveTimings",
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
    "solve",
]
