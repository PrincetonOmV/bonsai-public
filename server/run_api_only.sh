#!/bin/bash
source venv/bin/activate
export DISABLE_STREAMS=true
flask run --debug
