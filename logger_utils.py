#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用日志工具 (基于 AshleyMadisonLogger)
"""

import logging
import os
from datetime import datetime
from typing import Optional


class AshleyMadisonLogger:
    """通用日志工具"""
    
    def __init__(self, name: str = "App", log_dir: str = "./logs"):
        self.name = name
        self.log_dir = log_dir
        self.logger = None
        self._setup_logger()
    
    def _setup_logger(self):
        """设置日志"""
        os.makedirs(self.log_dir, exist_ok=True)
        
        self.logger = logging.getLogger(self.name)
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        
        if self.logger.handlers:
            self.logger.handlers.clear()
        
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        
        console_handler = logging.StreamHandler()
        console_level = os.environ.get('CONSOLE_LOG_LEVEL', 'INFO').upper()
        console_handler.setLevel(getattr(logging, console_level, logging.INFO))
        console_handler.setFormatter(formatter)
        self.logger.addHandler(console_handler)
        
        today = datetime.now().strftime('%Y-%m-%d')
        log_file = os.path.join(self.log_dir, f"{self.name}_{today}.log")
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        self.logger.addHandler(file_handler)
        
        error_log_file = os.path.join(self.log_dir, f"{self.name}_error_{today}.log")
        error_handler = logging.FileHandler(error_log_file, encoding='utf-8')
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(formatter)
        self.logger.addHandler(error_handler)
    
    def debug(self, message: str, *args, **kwargs):
        self.logger.debug(message, *args, **kwargs)
    
    def info(self, message: str, *args, **kwargs):
        self.logger.info(message, *args, **kwargs)
    
    def warning(self, message: str, *args, **kwargs):
        self.logger.warning(message, *args, **kwargs)
    
    def error(self, message: str, *args, **kwargs):
        self.logger.error(message, *args, **kwargs)
    
    def critical(self, message: str, *args, **kwargs):
        self.logger.critical(message, *args, **kwargs)
    
    def exception(self, message: str, *args, **kwargs):
        self.logger.exception(message, *args, **kwargs)


_logger_instance = None


def get_logger(name: str = "common_browser", log_dir: str = "./logs") -> AshleyMadisonLogger:
    """获取日志实例"""
    global _logger_instance
    if _logger_instance is None:
        _logger_instance = AshleyMadisonLogger(name, log_dir)
    return _logger_instance


def setup_logging(log_level: str = "INFO", log_dir: str = "./logs"):
    """设置日志级别"""
    logger = get_logger(log_dir=log_dir)
    level = getattr(logging, log_level.upper(), logging.INFO)
    logger.logger.setLevel(level)
    return logger
