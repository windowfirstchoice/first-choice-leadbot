"""Email each lead to Jack (Jack's choice, 2026-12-16, replaces texts).

Sent through Jack's own Gmail with an app password, to his "+leads" address,
so a Gmail filter can file every lead under the "Leads" label.
"""
import smtplib
from email.message import EmailMessage

from . import config


def email_jack(subject: str, reply: str, customer_said: str = "") -> None:
    msg = EmailMessage()
    msg["From"] = f"Enquiry assistant <{config.GMAIL_ADDRESS}>"
    msg["To"] = config.LEADS_TO
    msg["Subject"] = subject
    body = reply
    if customer_said:
        body += "\n\n\n----------\nThe chat so far:\n" + customer_said
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
        s.send_message(msg)
