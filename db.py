import psycopg2

def connect_db():
    return psycopg2.connect(
        dbname="portfolio_db",
        user="postgres",
        password="postgres",  # Replace with your actual password
        host="localhost",
        port="5432"
    )
