"""
Модуль парсеров новостных сайтов.
"""

from .ria import RiaParser
from .lenta import LentaParser
from .ngs24 import Ngs24Parser
from .nakedScience import NakedScienceParser
from .inducator import IndicatorParser
from .tass import TassParser
from .rbc import PrimRbcParser
from .habr import HabrParser

__all__ = [
    "RiaParser",
    "LentaParser",
    "Ngs24Parser",
    "NakedScienceParser",
    "IndicatorParser",
    "TassParser",
    "PrimRbcParser",
    "HabrParser"
]
