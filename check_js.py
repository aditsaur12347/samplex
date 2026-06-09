import urllib.request

data = urllib.request.urlopen('http://localhost:8080').read().decode('utf-8')
start = data.find('<script>')
end = data.find('</script>')
js = data[start+8:end]

with open('test_js.js', 'w', encoding='utf-8') as f:
    f.write(js)

lines = js.splitlines()
print(f"Total JS lines: {len(lines)}")
print()

# Check for the escHtml function and regex issue
for i, line in enumerate(lines):
    if 'replace(/' in line and '<' in line:
        print(f"Line {i+1} has regex with <: {repr(line[:80])}")

print()
# Look for lines where single-quote counting might be off due to backslash
for i, line in enumerate(lines):
    # Count unescaped single quotes
    in_str = False
    j = 0
    while j < len(line):
        ch = line[j]
        if ch == '\\' and j+1 < len(line):
            j += 2  # skip escaped char
            continue
        if ch == "'":
            in_str = not in_str
        j += 1
    if in_str:
        print(f"UNCLOSED STRING Line {i+1}: {line[:120]}")

print()
print("Line 228 (loadScriptList area):")
for i in range(225, min(232, len(lines))):
    print(f"  {i+1}: {repr(lines[i][:100])}")
