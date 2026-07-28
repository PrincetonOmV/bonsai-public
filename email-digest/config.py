import os
from dotenv import load_dotenv

load_dotenv()

# Bluesky 
BLUESKY_HANDLE = os.environ.get('BLUESKY_HANDLE')
BLUESKY_PASSWORD = os.environ.get('BLUESKY_PASSWORD')

# Resend
RESEND_API_KEY = os.environ.get('RESEND_API_KEY')
FROM_EMAIL = os.environ.get('FROM_EMAIL')
FROM_NAME = os.environ.get('FROM_NAME')

# Email Recipients
RECIPIENT_EMAILS = os.environ.get('RECIPIENT_EMAILS', '').split(',')
RECIPIENT_EMAILS = [email.strip() for email in RECIPIENT_EMAILS if email.strip()]

# Email Settings
EMAIL_SUBJECT = os.environ.get('EMAIL_SUBJECT')
