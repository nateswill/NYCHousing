import logging
import os
import time
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import pandas as pd
import requests
from sodapy import Socrata
from sqlalchemy import create_engine, text
from sqlalchemy.types import Integer, BigInteger, Float, Numeric, String
from sqlalchemy.engine import URL
from dotenv import load_dotenv

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

load_dotenv()

required_env_vars = ['DB_USERNAME', 'DB_PASSWORD', 'DB_HOST', 'DB_PORT', 'DB_NAME', 'APP_TOKEN']

# === SINGLE SOURCE OF TRUTH: Column → SQLAlchemy type ===
# Nullable columns are wrapped in .nullable(True) or left as-is (to_sql handles it)
# Use Numeric(p, s) for money/area fields to avoid float imprecision

PLUTO_SCHEMA = {
    # --- Identifiers (String to preserve leading zeros) ---
    'borough':        String(255),
    'block':          String(255),
    'lot':            String(255),
    'borocode':       String(255),
    'plutomapid':     String(255),
    'cd':             String(255),
    'ct2010':         String(255),
    'cb2010':         String(255),
    'bct2020':        String(255),
    'bctcb2020':      String(255),
    'schooldist':     String(255),
    'council':        String(255),
    'zipcode':        String(255),
    'firecomp':       String(255),
    'policeprct':     String(255),
    'healtharea':     String(255),
    'sanitboro':      String(255),
    'sanitsub':       String(255),
    'address':        String(255),
    'zonedist1':      String(255),
    'zonedist2':      String(255),
    'zonedist3':      String(255),
    'zonedist4':      String(255),
    'splitzone':      String(255),
    'bldgclass':      String(255),
    'landuse':        String(255),
    'easements':      String(255),
    'ownername':      String(255),
    'ownertype':      String(255),
    'areasource':     String(255),
    'ext':            String(255),
    'proxcode':       String(255),
    'irrlotcode':     String(255),
    'lottype':        String(255),
    'bsmtcode':       String(255),
    'zonemap':        String(255),
    'sanborn':        String(255),
    'taxmap':         String(255),
    'appdate':        String(255),
    'dcpedited':      String(255),
    'spdist1':        String(255),
    'spdist2':        String(255),
    'zmcode':         String(255),
    'edesignum':      String(255),
    'histdist':       String(255),
    'overlay1':       String(255),
    'overlay2':       String(255),
    'landmark':       String(255),
    'condono':        String(255),
    'firm07_flag':    String(255),
    'pfirm15_flag':   String(255),
    'version':        String(255),
    'bbl':            String(255),
    'appbbl':         String(255),
    'sanitdistrict':  String(255),
    'healthcenterdistrict': String(255),
    'tract2010':      String(255),
    'xcoord':         Numeric(12, 2),
    'ycoord':         Numeric(12, 2),
    'transitzone':    String(255),
    'mih_opt1':       String(255),
    'mih_opt2':       String(255),
    'mih_opt3':       String(255),
    'mih_opt4':       String(255),

    # --- Integer columns ---
    'numbldgs':       BigInteger,
    'yearbuilt':      Integer,
    'yearalter1':     Integer,
    'yearalter2':     Integer,

    # --- Float / Numeric columns ---
    # Use Numeric for monetary & area fields to preserve precision
    'lotarea':        Numeric(18, 2),
    'bldgarea':       Numeric(18, 2),
    'comarea':        Numeric(18, 2),
    'resarea':        Numeric(18, 2),
    'officearea':     Numeric(18, 2),
    'retailarea':     Numeric(18, 2),
    'garagearea':     Numeric(18, 2),
    'strgearea':      Numeric(18, 2),
    'factryarea':     Numeric(18, 2),
    'otherarea':      Numeric(18, 2),
    'assessland':     Numeric(18, 2),
    'assesstot':      Numeric(18, 2),
    'exempttot':      Numeric(18, 2),
    'numfloors':      Numeric(8, 1),
    'builtfar':       Numeric(8, 4),
    'residfar':       Numeric(8, 4),
    'commfar':        Numeric(8, 4),
    'facilfar':       Numeric(8, 4),
    'unitsres':       Integer,
    'unitstotal':     Integer,
    'lotfront':       Numeric(10, 2),
    'lotdepth':       Numeric(10, 2),
    'bldgfront':      Numeric(10, 2),
    'bldgdepth':      Numeric(10, 2),
    'ltdheight':      Numeric(10, 2),
    'latitude':       Numeric(9, 6),
    'longitude':      Numeric(9, 6),
    'affresfar':      Numeric(8, 4),
    'mnffar':         Numeric(8, 4)
}

# === Helpers: Convert and validate API values ===
def sql_type_to_pandas(sql_type):
    """Map SQLAlchemy types to pandas dtypes used during conversion."""
    sql_type_class = sql_type if isinstance(sql_type, type) else type(sql_type)
    if issubclass(sql_type_class, String):
        return 'string'
    if issubclass(sql_type_class, (Integer, BigInteger)):
        return 'Int64'
    if issubclass(sql_type_class, Float):
        return 'Float64'
    if issubclass(sql_type_class, Numeric):
        return 'decimal'
    return 'string'


def _log_coercions(column, source, invalid_mask):
    invalid_count = int(invalid_mask.sum())
    if invalid_count:
        examples = source[invalid_mask].astype('string').head(3).tolist()
        logger.warning(
            "Column %s: coercing %d invalid value(s) to NULL; examples=%s",
            column,
            invalid_count,
            examples,
        )


def convert_page(page_df: pd.DataFrame) -> pd.DataFrame:
    """Convert known columns, logging invalid numeric values before nulling them."""
    for col, sql_type in PLUTO_SCHEMA.items():
        if col not in page_df.columns:
            continue
        target = sql_type_to_pandas(sql_type)
        source = page_df[col]

        if target == 'decimal':
            converted = []
            invalid_values = []
            for value in source:
                if pd.isna(value):
                    converted.append(None)
                    invalid_values.append(False)
                    continue
                try:
                    decimal_value = Decimal(str(value))
                    if not decimal_value.is_finite():
                        raise InvalidOperation
                except (InvalidOperation, ValueError, TypeError):
                    converted.append(None)
                    invalid_values.append(True)
                else:
                    converted.append(decimal_value)
                    invalid_values.append(False)
            _log_coercions(
                col,
                source,
                pd.Series(invalid_values, index=source.index, dtype=bool),
            )
            page_df[col] = pd.Series(converted, index=source.index, dtype=object)
        elif target in ('Int64', 'Float64'):
            numeric = pd.to_numeric(source, errors='coerce')
            invalid = source.notna() & numeric.isna()
            _log_coercions(col, source, invalid)
            if target == 'Int64':
                fractional = numeric.notna() & numeric.mod(1).ne(0)
                _log_coercions(col, source, fractional)
                numeric = numeric.mask(fractional)
            page_df[col] = numeric.astype(target)
        else:
            page_df[col] = source.astype('string')
    return page_df


def normalize_columns(page_df: pd.DataFrame) -> pd.DataFrame:
    page_df.columns = [column.lower().replace(' ', '_') for column in page_df.columns]
    if page_df.columns.duplicated().any():
        duplicates = page_df.columns[page_df.columns.duplicated()].tolist()
        raise ValueError(f"API page contains duplicate normalized columns: {duplicates}")
    return page_df


def prepare_page(page_data) -> pd.DataFrame:
    """Align each API page to the complete, declared schema before loading."""
    page_df = normalize_columns(pd.DataFrame(page_data))
    unexpected_columns = [column for column in page_df.columns if column not in PLUTO_SCHEMA]
    if unexpected_columns:
        raise ValueError(f"Unexpected columns in Socrata response: {unexpected_columns}")
    for column in PLUTO_SCHEMA:
        if column not in page_df.columns:
            page_df[column] = None
    page_df = page_df[list(PLUTO_SCHEMA)]
    return convert_page(page_df)


API_LIMIT = 10000
API_MAX_RETRIES = 5
API_TIMEOUT_SECONDS = 30
TABLE_NAME = 'nyc_pluto_data'
DATASET_ID = '64uk-42ks'
DOMAIN = 'data.cityofnewyork.us'


def fetch_pluto_data(client, dataset_id, params):
    """Fetch one page, retrying transient network errors and API responses."""
    for attempt in range(1, API_MAX_RETRIES + 1):
        try:
            page_data = client.get(dataset_id, **params)
        except requests.exceptions.HTTPError as exc:
            response = exc.response
            status_code = response.status_code if response is not None else None
            retryable = status_code == 429 or (
                status_code is not None and 500 <= status_code < 600
            )
            if not retryable or attempt == API_MAX_RETRIES:
                raise
            delay = min(2 ** (attempt - 1), 30)
            logger.warning(
                "Socrata returned HTTP %s; retrying attempt %d/%d in %d seconds",
                status_code,
                attempt + 1,
                API_MAX_RETRIES,
                delay,
            )
            time.sleep(delay)
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ):
            if attempt == API_MAX_RETRIES:
                raise
            delay = min(2 ** (attempt - 1), 30)
            logger.warning(
                "Transient Socrata connection error; retrying attempt %d/%d in %d seconds",
                attempt + 1,
                API_MAX_RETRIES,
                delay,
                exc_info=True,
            )
            time.sleep(delay)
        else:
            if not isinstance(page_data, list):
                raise TypeError(
                    f"Expected a list of records from Socrata, got "
                    f"{type(page_data).__name__}"
                )
            if any(not isinstance(record, dict) for record in page_data):
                raise TypeError("Socrata page contains a non-object record")
            return page_data

    raise RuntimeError("Socrata retry loop exited unexpectedly")


def load_pluto_data(client, engine):
    """Stream API pages into a staging table, then atomically replace the target."""
    staging_table = f"{TABLE_NAME}_staging_{uuid4().hex}"
    offset = 0
    total_rows = 0
    page_number = 0

    with engine.begin() as connection:
        while True:
            params = {
                '$limit': API_LIMIT,
                '$offset': offset,
                '$order': ':id',
            }
            page_data = fetch_pluto_data(client, DATASET_ID, params)
            if not page_data:
                break

            page_df = prepare_page(page_data)
            sql_dtypes = {
                column: PLUTO_SCHEMA[column]
                for column in page_df.columns
                if column in PLUTO_SCHEMA
            }
            page_df.to_sql(
                staging_table,
                connection,
                if_exists='fail' if page_number == 0 else 'append',
                index=False,
                dtype=sql_dtypes,
                chunksize=API_LIMIT,
            )

            page_number += 1
            total_rows += len(page_data)
            offset += len(page_data)
            logger.info(
                "Loaded API page %d (%d rows; %d total)",
                page_number,
                len(page_data),
                total_rows,
            )

        if total_rows == 0:
            raise RuntimeError(
                "Socrata returned no records; refusing to replace the existing table"
            )

        preparer = connection.dialect.identifier_preparer
        quoted_staging = preparer.quote(staging_table)
        quoted_target = preparer.quote(TABLE_NAME)
        connection.execute(text(f"DROP TABLE IF EXISTS {quoted_target}"))
        connection.execute(
            text(f"ALTER TABLE {quoted_staging} RENAME TO {quoted_target}")
        )

    logger.info("Successfully replaced %s with %d records", TABLE_NAME, total_rows)
    return total_rows


def main():
    missing = [var for var in required_env_vars if not os.getenv(var)]
    if missing:
        raise ValueError(f"Missing environment variables: {missing}")

    url_object = URL.create(
        "postgresql+psycopg2",
        username=os.getenv('DB_USERNAME'),
        password=os.getenv('DB_PASSWORD'),
        host=os.getenv('DB_HOST'),
        port=int(os.getenv('DB_PORT')),
        database=os.getenv('DB_NAME'),
    )

    engine = None
    try:
        engine = create_engine(
            url_object,
            pool_size=10,
            max_overflow=20,
            pool_recycle=3600,
            connect_args={'connect_timeout': 10},
        )
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        logger.info("Database connected successfully")

        with Socrata(DOMAIN, os.getenv('APP_TOKEN'), timeout=API_TIMEOUT_SECONDS) as client:
            load_pluto_data(client, engine)
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        logger.exception("ETL failed")
        raise