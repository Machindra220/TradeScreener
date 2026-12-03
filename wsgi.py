import sys

# Force UTF-8 for emoji/Unicode output on Windows without breaking the stream
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from app import create_app
from waitress import serve

app = create_app()

if __name__ == "__main__":
    print("Starting server on http://0.0.0.0:5006")
    serve(app, host="0.0.0.0", port=5006)