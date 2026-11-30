"""
Versus AI Autonomous Provider Onboarding System
Enterprise module for automated registration, credential acquisition,
secure DPAPI vault storage, and live model verification.
"""
from .vault import SecretVault, vault
from .catalog import ONBOARDING_CATALOG, PriorityGroup, get_onboarding_meta
from .engine import OnboardingEngine, onboarding_engine
