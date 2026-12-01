"""Taunet source modules. Each file registers one module with `@source`.

All requests are passive reads of publicly published data. Every module owns
its own tests + fixtures and raises SourceDegraded when a feed's layout
changes instead of silently returning empty.
"""

from ..config import USER_AGENT

# Importing the modules registers their sources.
from . import (  # noqa: F401
    github_policy,
    security_txt,
    governance,
    audit_reports,
    platforms,
    mantis_mcp,
    scope_commits,
    secret_scan,
    deploys,
    news,
    bounty_index,
    scope_changelog,   # I5: bounty-targets-data mirror
    oss_fuzz_signal,   # I6: OSS-Fuzz pre-signal
    feed_watch,        # Phase 1: public RSS early warning
    bountyindex_enrich,  # Phase 1: free reward and primary URL enrichment
    policy_archive,      # Phase 2: policy versions and clause alerts
)
from ..core.registry import SourceDegraded, source  # noqa: F401

__all__ = ["USER_AGENT", "SourceDegraded", "source"]