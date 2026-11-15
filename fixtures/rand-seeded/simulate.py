import csv
import random

random.seed(0)
rows = [(i, random.gauss(0, 1)) for i in range(20)]
with open("results.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["i", "x"])
    w.writerows(rows)
