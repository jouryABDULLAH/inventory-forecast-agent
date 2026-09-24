from googleapiclient.discovery import build
from auth import get_credentials
from scopes import SCOPES

creds = get_credentials(SCOPES)

# Gmail: 5 most recent message IDs
gmail = build("gmail", "v1", credentials=creds)
msgs = gmail.users().messages().list(userId="me", maxResults=5).execute()
print(len(msgs.get("messages", [])), "messages found")

# Drive: 5 files
drive = build("drive", "v3", credentials=creds)
files = drive.files().list(pageSize=5, fields="files(id,name,mimeType)").execute()
print([f["name"] for f in files.get("files", [])])