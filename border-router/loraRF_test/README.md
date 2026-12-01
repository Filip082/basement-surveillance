# LoRaRF receive test (run on the Pi host)

    sudo apt install -y python3-venv python3-dev
    python3 -m venv --system-site-packages ~/lrf && . ~/lrf/bin/activate
    pip install LoRaRF
    python3 rx_test.py 1.8 60

Stop the router container first (`docker compose down`) so nothing else uses SPI/GPIO.
Reset the nRF so it sends "Hello world". Expected: begin OK, then packets printed.
Send me the whole output, including any Python traceback.
