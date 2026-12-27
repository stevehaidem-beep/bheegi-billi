"""Compatibility shim – all temp-mail logic now lives in mail_tm.py (smvmail backend)."""
from controllers.mail_tm import MailTmClient, client_from_config, FIXED_PASSWORD

__all__ = ["MailTmClient", "client_from_config", "FIXED_PASSWORD"]
