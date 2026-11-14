"""Transactional messaging: email, SMS, WhatsApp and push.

Callers go through ``send_notification``. It fans out to one observer per
channel, and each observer picks its provider from a factory.
"""
