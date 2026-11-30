# Host build of the sender for the interop test (no Zephyr needed):
#   make -C master-node/test/host && pytest border-router/tests
CFLAGS ?= -std=c11 -Wall -Wextra -O1 -g
sim_sender: sim_sender.c ../../src/lora/lora_link.c ../../src/lora/lora_proto.c
	$(CC) $(CFLAGS) -I../../src/lora -o $@ $^
clean:
	rm -f sim_sender
