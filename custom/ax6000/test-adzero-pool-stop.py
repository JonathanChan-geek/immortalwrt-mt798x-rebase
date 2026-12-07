#!/usr/bin/env python3
"""Exercise the exact patch using a router's ucode, with stubbed service I/O."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess

spec = importlib.util.spec_from_file_location('patch', Path(__file__).with_name('patch-adzero-nikki.py'))
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)

STUB = '''
let root='', calls=0, disconnected=0;
let fs={access:()=>INIT_EXISTS};
function service_command(name, operation){return [name,operation];}
function system(argv){
    if(argv[0]!='adzero-dns'||argv[1]!='stop')die('unexpected service mutation');
    calls++;return STOP_STATUS;
}
function connect(){return RPC_AVAILABLE?{
    call:(object,method,args)=>{
        if(object!='service'||method!='list'||args.name!='adzero-dns')die('unexpected RPC');
        return SERVICE_STATE;
    },
    disconnect:()=>{disconnected++;}
}:null;}
function check_stop(){
IMPLEMENTATION
}
check_stop();
print(sprintf('%J\\n',{calls,disconnected}));
'''

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh', required=True, help='Existing router SSH target; no actual services are called')
    args = parser.parse_args()
    cases = [
        ('absent', {}, True, True, 0, 0, None),
        ('registered', {'adzero-dns': {'instances': {}}}, True, True, 0, 1, None),
        ('stop-failed', {'adzero-dns': {}}, True, True, 1, None, 'stop failed'),
        ('rpc-unavailable', {}, False, True, 0, None, 'Cannot inspect'),
        ('rpc-invalid', None, True, True, 0, None, 'Cannot inspect'),
        ('no-init-script', {}, False, False, 0, 0, None),
    ]
    for name, state, rpc, init, stop, calls, error in cases:
        script = STUB.replace('IMPLEMENTATION', patch.POOL_STOP_PATCH)
        for key, value in {'SERVICE_STATE':state,'RPC_AVAILABLE':rpc,'INIT_EXISTS':init,'STOP_STATUS':stop}.items():
            script = script.replace(key, json.dumps(value))
        result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                                 '-o', 'ConnectTimeout=8', args.ssh, 'ucode -'],
                                input=script.encode(), capture_output=True, timeout=20)
        if error:
            assert result.returncode != 0 and error in result.stderr.decode(), (name,result.stdout,result.stderr)
        else:
            assert result.returncode == 0, (name,result.stderr)
            actual=json.loads(result.stdout)
            assert actual == {'calls':calls,'disconnected':int(init)}, (name,actual)
        print(name + ': PASS')

if __name__ == '__main__':
    main()
