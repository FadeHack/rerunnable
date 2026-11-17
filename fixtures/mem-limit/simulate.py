from mem_limit import mean

blocks = []
for i in range(256):
    blocks.append(b"x" * (64 * 2**20))
print(mean([float(len(b)) for b in blocks]))
