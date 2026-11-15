import csv

from abs_path import mean

with open("/Users/alice/data/input.csv") as f:
    xs = [float(row["x"]) for row in csv.DictReader(f)]
print(mean(xs))
