import json
import sys

filepath = r'c:\NISAR stuffs\PolInSAR.ipynb'
try:
    with open(filepath, 'r', encoding='utf-8') as f:
        data = json.load(f)
        
    for cell in data.get('cells', []):
        if cell.get('cell_type') == 'code':
            new_source = []
            for line in cell.get('source', []):
                # We specifically want to allowlist the line that detect-secrets flags
                if '/science/LSAR/GUNW/grids/frequencyA/unwrappedInterferogram/HH' in line and 'pragma: allowlist secret' not in line:
                    line = line.replace('\n', '  # pragma: allowlist secret\n')
                new_source.append(line)
            cell['source'] = new_source

    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1)
        
    print("Successfully patched PolInSAR.ipynb")
except Exception as e:
    print("Error:", e)
    sys.exit(1)
