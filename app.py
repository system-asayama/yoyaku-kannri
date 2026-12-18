"""gunicorn の起動口（`gunicorn app:app`）。"""
from yoyaku import create_app

app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=8000)
