import http.server
import socketserver
import webbrowser
import os

PORT = 8000

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=os.path.dirname(__file__), **kwargs)

def main():
    # Change to script directory
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    
    print("=" * 50)
    print("Warehouse Network Dashboard")
    print("=" * 50)
    print()
    print(f"Server starting on http://localhost:{PORT}")
    print()
    print("Available files:")
    for file in os.listdir('.'):
        if file.endswith(('.html', '.js', '.txt', '.py')):
            print(f"  • {file}")
    print()
    print("Opening browser...")
    print("Press Ctrl+C to stop the server")
    print("-" * 50)
    
    # Open browser
    webbrowser.open(f'http://localhost:{PORT}/warehouse_dashboard.html')
    
    # Start server
    with socketserver.TCPServer(("", PORT), Handler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServer stopped.")

if __name__ == "__main__":
    main()