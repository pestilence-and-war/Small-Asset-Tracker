"""The main entry point for the application.

This script initializes and seeds the database, then starts the Waitress
production server to serve the Flask application.
"""
import sys
import socket
from waitress import serve
from app import app
from app.database import init_db, seed_db


def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('10.255.255.255', 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip


# Initialize and seed the database
init_db()
seed_db()

local_ip = get_local_ip()
phone_url = f"http://{local_ip}:5000"

print("=" * 60)
print("  Pantry Manager is running!")
print(f"  Local PC:      http://localhost:5000")
print(f"  Phone (Wi-Fi): {phone_url}")
print("=" * 60)

try:
    import qrcode
    qr = qrcode.QRCode(border=1)
    qr.add_data(phone_url)
    qr.make(fit=True)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print("\nScan to open on your phone:")
    qr.print_ascii(invert=True)
    print()
except Exception:
    pass

serve(app, host="0.0.0.0", port=5000)
