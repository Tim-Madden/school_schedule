# Goal Solve

## Set up environment

```console
conda create -n goal_solve_env python=3.11 -y
conda activate goal_solve_env
conda install pandas openpyxl -y
conda install -c conda-forge pandera -y
pip install -e packages/schedule_validator --no-deps
```

Run `python driver.py` to read and validate the demo workbook.


