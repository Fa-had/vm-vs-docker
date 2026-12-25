#!/usr/bin/env bash

PROJECT_DIR="/home/fahad/Fahad/vm-vs-docker"

VM_NAME="benchmark-vm"
VM_USER="ubuntu"
VM_KEY="$HOME/.ssh/vm_benchmark"

CONTAINER_NAME="benchmark-container"
IMAGE_NAME="vm-docker-benchmark:1.0"

VM_DISK="$PROJECT_DIR/vm/disks/benchmark-vm.qcow2"

RUNS=5
REQUESTS=5000
CONCURRENCIES=(10 50 100)

RESULTS_DIR="$PROJECT_DIR/results"
GRAPHS_DIR="$PROJECT_DIR/graphs"
