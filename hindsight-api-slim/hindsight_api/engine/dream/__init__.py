"""Dream engine for sleep-time compaction, hard pruning, and skill/rule promotion."""

from .executor import apply_dream_proposals, gc_expired_dream_proposals, reject_dream_proposals
from .models import (
    DreamActionType,
    DreamMode,
    DreamProposalRecord,
    DreamRunRecord,
    DreamRunStats,
    ManagedSkillRecord,
)
from .orchestrator import run_dream_job

__all__ = [
    "DreamActionType",
    "DreamMode",
    "DreamProposalRecord",
    "DreamRunRecord",
    "DreamRunStats",
    "ManagedSkillRecord",
    "apply_dream_proposals",
    "gc_expired_dream_proposals",
    "reject_dream_proposals",
    "run_dream_job",
]
