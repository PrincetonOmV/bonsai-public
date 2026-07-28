import logging
import os
from datetime import datetime, timezone
import threading

class ScheduledGenerationLogger:
    """
    Creates a separate log file for each scheduled feed generation
    with comprehensive logging of the entire process
    """
    
    def __init__(self):
        self.loggers = {}  # job_id -> logger mapping
        self.log_lock = threading.Lock()
        
        # Create scheduled-logs directory if it doesn't exist
        os.makedirs('logs/scheduled-generations', exist_ok=True)
    
    def create_job_logger(self, job_id, user_did, feed_id, is_incremental=False):
        """Create a dedicated logger for this specific job"""
        with self.log_lock:
            # Generate timestamp for filename
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]  # Include milliseconds
            mode = "incremental" if is_incremental else "full"
            
            # Create filename: scheduled_YYYYMMDD_HHMMSS_mmm_mode_jobid.log
            log_filename = f'logs/scheduled-generations/scheduled_{timestamp}_{mode}_{job_id[:8]}.log'
            
            # Create dedicated logger for this job
            job_logger = logging.getLogger(f"scheduled_job_{job_id}")
            job_logger.setLevel(logging.INFO)
            
            # Clear any existing handlers
            job_logger.handlers = []
            
            # Create file handler
            file_handler = logging.FileHandler(log_filename)
            file_handler.setLevel(logging.INFO)
            
            # Create detailed formatter for scheduled runs
            formatter = logging.Formatter(
                '%(asctime)s [%(levelname)s] %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S'
            )
            file_handler.setFormatter(formatter)
            
            job_logger.addHandler(file_handler)
            
            # Store logger reference
            self.loggers[job_id] = {
                'logger': job_logger,
                'filename': log_filename,
                'handler': file_handler
            }
            
            # Log initial job info
            job_logger.info("=" * 80)
            job_logger.info(f"SCHEDULED FEED GENERATION STARTED")
            job_logger.info("=" * 80)
            job_logger.info(f"Job ID: {job_id}")
            job_logger.info(f"User DID: {user_did}")
            job_logger.info(f"Feed ID: {feed_id}")
            job_logger.info(f"Mode: {mode.upper()}")
            job_logger.info(f"Timestamp: {datetime.now(timezone.utc).isoformat()}")
            job_logger.info(f"Log File: {log_filename}")
            job_logger.info("-" * 80)
            
            return job_logger
    
    def get_job_logger(self, job_id):
        """Get the logger for a specific job"""
        with self.log_lock:
            if job_id in self.loggers:
                return self.loggers[job_id]['logger']
            return None
    
    def finalize_job_logger(self, job_id, success=True, error_message=None):
        """Clean up and finalize the logger for a job"""
        with self.log_lock:
            if job_id in self.loggers:
                job_logger = self.loggers[job_id]['logger']
                handler = self.loggers[job_id]['handler']
                filename = self.loggers[job_id]['filename']
                
                # Log completion
                job_logger.info("-" * 80)
                if success:
                    job_logger.info("SCHEDULED FEED GENERATION COMPLETED SUCCESSFULLY")
                else:
                    job_logger.info("SCHEDULED FEED GENERATION FAILED")
                    if error_message:
                        job_logger.error(f"Error: {error_message}")
                
                job_logger.info(f"End Time: {datetime.now(timezone.utc).isoformat()}")
                job_logger.info("=" * 80)
                
                # Close handler and remove logger
                handler.close()
                job_logger.removeHandler(handler)
                
                # Clean up
                del self.loggers[job_id]
                
                return filename
            return None

# Global instance
scheduled_generation_logger = ScheduledGenerationLogger()
