import sys
import os
import pandas as pd
from sqlalchemy import create_engine, text, URL
import ollama
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

def get_sql_from_llm(user_prompt):
    """
    Generates a SQL query from the LLM based on the user's prompt and database schema.
    """
    # 1. Database Connection Setup (inside function to ensure env vars are loaded)
    db_username = os.getenv('DB_USERNAME')
    db_password = os.getenv('DB_PASSWORD')
    db_host = os.getenv('DB_HOST')
    db_port = os.getenv('DB_PORT')
    db_name = os.getenv('DB_NAME')

    if not all([db_username, db_password, db_host, db_port, db_name]):
        raise EnvironmentError("Missing one or more database environment variables (DB_USERNAME, DB_PASSWORD, etc.)")

    url_object = URL.create(
        "postgresql",
        username=db_username,
        password=db_password,
        host=db_host,
        port=int(db_port),
        database=db_name
    )

    engine = create_engine(url_object)

    # 2. Get Schema
    schema_info = pd.read_sql(f"""
        SELECT column_name, data_type 
        FROM information_schema.columns 
        WHERE table_name = 'nyc_pluto_data'
    """, engine)
    schema_str = schema_info.to_string(index=False)
    
    # 3. Construct the System Prompt
    system_message = f"""
    You are a SQL expert. Given the following PostgreSQL table schema, write a SQL query that answers the user's request. 
    Return ONLY the raw SQL code text. Do not include markdown code block formatting (like ```sql) or explanations.
    
    Table: nyc_pluto_data
    Schema: 
    {schema_str}
    """
    
    # 4. Call Ollama
    try:
        response = ollama.chat(model='deepseek-r1:14b', messages=[
            {'role': 'system', 'content': system_message},
            {'role': 'user', 'content': user_prompt},
        ])
    except Exception as e:
        raise ConnectionError(f"Failed to connect to Ollama: {e}")
    
    sql_raw = response['message']['content'].strip()
    
    # --- Clean up Markdown Fences ---
    # Remove starting block
    if sql_raw.startswith("```sql"):
        sql_raw = sql_raw[6:]
    elif sql_raw.startswith("```"):
        sql_raw = sql_raw[3:]
        
    # Remove ending block
    if sql_raw.endswith("```"):
        sql_raw = sql_raw[:-3]
        
    return sql_raw.strip()


def run_query():
    """
    Main execution logic to query the database using LLM-generated SQL.
    """
    # Prompt user for query input
    query_request = input("Please enter your SQL query request: ")
    
    if not query_request.strip():
        print("Query request cannot be empty.")
        return
    
    try:
        generated_sql = get_sql_from_llm(query_request)
        print(f"--- Generated SQL ---\n{generated_sql}\n")

        # Setup engine for execution
        db_username = os.getenv('DB_USERNAME')
        db_password = os.getenv('DB_PASSWORD')
        db_host = os.getenv('DB_HOST')
        db_port = os.getenv('DB_PORT')
        db_name = os.getenv('DB_NAME')

        url_object = URL.create(
            "postgresql",
            username=db_username,
            password=db_password,
            host=db_host,
            port=int(db_port),
            database=db_name
        )
        engine = create_engine(url_object)

        # Run the generated SQL against the database
        with engine.connect() as conn:
            result_df = pd.read_sql(text(generated_sql), conn)

        print("--- Query Results ---")
        print(result_df)

    except Exception as e:
        print(f"An error occurred: {e}")
    finally:
        if 'engine' in locals():
            engine.dispose()

if __name__ == "__main__":
    run_query()