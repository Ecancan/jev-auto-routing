with open('tests/test_go_subscription.py', 'r') as f:
    lines = f.readlines()
i = next(j for j, line in enumerate(lines) if 'def test_requires_prefix_or_bare_go_model' in line and j >= 40)
lines[i+1:] = ['    ' + l if not l.startswith('def ') else l for l in lines[i+1:]]
lines.insert(i+1, '\n')
with open('tests/test_go_subscription.py', 'w') as f:
    f.writelines(lines)
