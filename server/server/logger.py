import logging
import sys
import os
import datetime

# Create logs directory if it doesn't exist
os.makedirs('logs', exist_ok=True)

# Generate a unique log filename with timestamp
current_time = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
log_filename = f'logs/myfeedbuilder_server_logs_{current_time}.log'

# Configure logger
logger = logging.getLogger("myfeedbuilder-server")
logger.setLevel(logging.INFO)

# Clear any existing handlers
if logger.handlers:
    logger.handlers = []

# Console handler with color formatting
class ColoredFormatter(logging.Formatter):
    """Custom formatter with colors"""
    COLORS = {
        'DEBUG': '\033[36m',     # Cyan
        'INFO': '\033[32m',      # Green
        'WARNING': '\033[33m',   # Yellow
        'ERROR': '\033[31m',     # Red
        'CRITICAL': '\033[41m',  # Red background
        'RESET': '\033[0m'       # Reset color
    }
    
    def format(self, record):
        log_message = super().format(record)
        color = self.COLORS.get(record.levelname, self.COLORS['RESET'])
        return f"{color}{log_message}{self.COLORS['RESET']}"

# Create console handler with custom formatter
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.INFO)
console_format = '%(asctime)s [%(levelname)s] %(message)s'
console_formatter = ColoredFormatter(console_format, datefmt='%Y-%m-%d %H:%M:%S')
console_handler.setFormatter(console_formatter)
logger.addHandler(console_handler)

# Create file handler with timestamp-based filename
file_handler = logging.FileHandler(log_filename)
file_handler.setLevel(logging.DEBUG)  # Log everything to file
file_format = '%(asctime)s [%(levelname)s] %(pathname)s:%(lineno)d - %(message)s'
file_formatter = logging.Formatter(file_format, datefmt='%Y-%m-%d %H:%M:%S')
file_handler.setFormatter(file_formatter)
logger.addHandler(file_handler)

# Create a symlink to the most recent log file
latest_log_symlink = 'logs/latest.log'
try:
    # Remove the link if it exists
    if os.path.lexists(latest_log_symlink):
        os.remove(latest_log_symlink)
    
    # Create relative path for symlink to work correctly
    rel_path = os.path.basename(log_filename)
    os.symlink(rel_path, latest_log_symlink)
    logger.info(f"Logging to {log_filename}")
except Exception as e:
    logger.warning(f"Could not create symlink to latest log: {str(e)}")

# Don't propagate to root logger
logger.propagate = False

# Dedicated one-line scheduled runs logger
scheduled_logger = logging.getLogger("scheduled-runs")
scheduled_logger.setLevel(logging.INFO)

# Clear any existing handlers
if scheduled_logger.handlers:
    scheduled_logger.handlers = []

scheduled_file_handler = logging.FileHandler('logs/scheduled_runs.log')
scheduled_file_handler.setLevel(logging.INFO)
scheduled_formatter = logging.Formatter(
    '%(asctime)s %(message)s', datefmt='%Y-%m-%d %H:%M:%S'
)
scheduled_file_handler.setFormatter(scheduled_formatter)
scheduled_logger.addHandler(scheduled_file_handler)

scheduled_logger.propagate = False
