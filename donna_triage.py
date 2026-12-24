#!/usr/bin/env python3
"""Donna • Linux, Python 3.9+. Read-only parked F-150 triage.
Adapted from Mark's alita_f150.py. Use --demo for simulated input.
Only use --live with this truck. Vehicle identity is manually confirmed.
"""
import sqlite3, threading, json, http.client, uuid
from contextlib import closing
import argparse
import csv
from datetime import datetime
import fcntl
import os
from pathlib import Path
import re
import select
import sys
import termios
import time
import tty

# Adapter-local setup: default settings, no echo or linefeeds, headers
# visible, protocol memory off, CAN 11/500, automatic formatting, PCM.
SETUP = ("ATD", "ATE0", "ATL0", "ATH1", "ATM0", "ATTP6", "ATCAF1", "ATSH7E0")
MEASURES = {
    "0C": ("rpm", 2, lambda n: n/4),
    "42": ("pcm_volts", 2, lambda n: n/1000),
    "05": ("coolant_F", 1, lambda n: (n-40)*1.8 + 32),
    "04": ("load_pct", 1, lambda n: n*100/255),
    "06": ("short_trim_B1_pct", 1, lambda n: (n-128)*100/128),
    "08": ("short_trim_B2_pct", 1, lambda n: (n-128)*100/128),
    "07": ("long_trim_B1_pct", 1, lambda n: (n-128)*100/128),
    "09": ("long_trim_B2_pct", 1, lambda n: (n-128)*100/128),
}
CODES = {"03": "stored", "07": "pending", "0A": "permanent"}
ALLOWED = ({"ATI", "0100", "0120", "0140", "020200"} | set(SETUP) |
           set(CODES) | {"01"+p for p in MEASURES} | {"02"+p+"00" for p in MEASURES})
RATES = (115200, 38400, 1000000, 9600, 230400, 500000, 2000000)
FIELDS = ("time_local", "phase", "stored", "pending", "permanent", "freeze_code",
          *(x[0] for x in MEASURES.values()), "unavailable")

def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")

def ports():
    return sorted(p for p in Path("/dev").glob("tty*")
                  if re.fullmatch(r"tty(?:USB|ACM)\d+", p.name) and p.is_char_device())

def choose_port():
    found = ports()
    if not found:
        input("Connect the vLinker FS USB to the OBD port and laptop, then press Enter. ")
        time.sleep(0.5)
        found = ports()
    if not found:
        raise RuntimeError("No USB serial port found. Check the plug and run lsusb.")
    for i, p in enumerate(found, 1):
        labels = [q.name for q in Path("/dev/serial/by-id").glob("*") if q.resolve() == p]
        print(f"{i}. {p}", *labels)
    pick = input("Choose the number of the vLinker only. If uncertain, press Enter to stop. ").strip()
    if pick not in [str(i) for i in range(1, len(found)+1)]:
        raise RuntimeError("No port selected. Run with --list before and after plugging in.")
    return found[int(pick)-1]

def send(fd, command, seconds=3.0):
    if command not in ALLOWED:
        raise ValueError("Request outside the read-only list")
    data = (command+"\r").encode("ascii")
    if os.write(fd, data) != len(data):
        raise OSError("Short USB write")
    end = time.monotonic() + seconds
    buf = bytearray()
    while b">" not in buf:
        if not select.select([fd], [], [], max(0.0, end-time.monotonic()))[0]:
            raise TimeoutError(f"No adapter prompt after {command}. Check cable and ignition.")
        block = os.read(fd, 1024)
        if not block or len(buf) > 8192:
            raise OSError("Lost serial link or invalid reply")
        buf.extend(block)
    lines = buf.split(b">", 1)[0].decode("ascii", "replace").upper().splitlines()
    return [s.strip() for s in lines if s.strip() and s.strip() != command]

def identify(fd):
    for rate in RATES:
        speed = getattr(termios, "B"+str(rate), None)
        if speed is None:
            continue
        flags = termios.tcgetattr(fd)
        flags[4] = flags[5] = speed
        try:
            termios.tcsetattr(fd, termios.TCSANOW, flags)
        except termios.error:
            continue
        time.sleep(0.10)
        termios.tcflush(fd, termios.TCIOFLUSH)
        try:
            ident = " ".join(send(fd, "ATI", 0.85))
        except TimeoutError:
            continue
        if re.search(r"ELM327|VLINKER|VGATE|OBDLINK|STN\d+", ident):
            print(f"USB adapter responded at {rate} baud. ID {ascii(ident[:80])}")
            return
    raise RuntimeError("No recognized adapter ID. Check adapter power, port and baud rate.")

def payload(lines):
    """Reassemble ISO-TP single or consecutive frames from 7E8 only."""
    data = bytearray()
    length, seq = None, 1
    for line in lines:
        s = "".join(line.split())
        if not s.startswith("7E8"):
            continue
        frame = bytes.fromhex(s[3:])
        if not 2 <= len(frame) <= 8:
            raise ValueError("frame size")
        if length is None:
            if 0 < frame[0] <= 7:
                length = frame[0]
                data.extend(frame[1:])
            elif frame[0] >> 4 == 1:
                length = ((frame[0] & 15) << 8) | frame[1]
                if length < 8 or len(frame) != 8:
                    raise ValueError("bad first frame")
                data.extend(frame[2:])
            else:
                raise ValueError("unexpected frame")
        elif frame[0] == 0x20 + (seq % 16):
            data.extend(frame[1:])
            seq += 1
        else:
            raise ValueError("frame sequence")
        if len(data) >= length:
            return bytes(data[:length])
    raise ValueError("no complete PCM response")

def request(exchange, cmd):
    lines = exchange(cmd)
    if any(x in ("CAN ERROR", "BUS ERROR", "STOPPED", "UNABLE TO CONNECT", "BUS OFF")
           for x in lines):
        raise RuntimeError("CAN communication failed. Check ignition and adapter connection.")
    reply = payload(lines)
    query = bytes.fromhex(cmd)
    expected = bytes([query[0] + 0x40]) + query[1:]
    if not reply.startswith(expected):
        raise ValueError("missing or negative reply")
    return reply[len(expected):]

def code(two):
    if len(two) != 2 or two == b"\0\0":
        raise ValueError("missing code")
    n = int.from_bytes(two, "big")
    return "PCBU"[n >> 14] + f"{n & 0x3fff:04X}"

def codes(data):
    if not data or len(data) != 1 + 2*data[0]:
        raise ValueError("incomplete code list")
    return " ".join(code(data[i:i+2]) for i in range(1, len(data), 2)) or "none"

def supported(exchange):
    result = set()
    for base in (0, 32, 64):
        if base and f"{base:02X}" not in result:
            break
        try:
            bits = request(exchange, f"01{base:02X}")
            if len(bits) != 4:
                raise ValueError("invalid support map")
        except ValueError:
            if not base:
                raise RuntimeError("USB OK, PCM not verified. Check key ON, engine off and connector.")
            break
        mask = int.from_bytes(bits, "big")
        result.update(f"{base+i+1:02X}" for i in range(32) if mask & (1 << (31-i)))
    return result

def sample(exchange, pids, frozen=False):
    values, missing = {}, []
    for pid, (name, width, scale) in MEASURES.items():
        if pid not in pids:
            missing.append(name)
            continue
        try:
            raw = request(exchange, "02"+pid+"00" if frozen else "01"+pid)
            if len(raw) != width:
                raise ValueError("wrong size")
            values[name] = round(scale(int.from_bytes(raw, "big")), 3)
        except ValueError:
            missing.append(name)
    values["unavailable"] = " ".join(missing)
    return values

def faults(exchange):
    result = {}
    for cmd, name in CODES.items():
        try:
            result[name] = codes(request(exchange, cmd))
        except ValueError:
            result[name] = "unknown"
    return result


def demo_exchange(cmd):
    # Synthetic, fixed test frames. This function cannot open a port or a file.
    example = {"0100":"41 00 BF FF A8 13", "0120":"41 20 00 00 00 01",
               "0140":"41 40 40 00 00 00", "03":"43 01 03 65",
               "07":"47 01 03 69", "0A":"4A 00", "020200":"42 02 00 03 65"}
    values = {"0C":"0B B8", "42":"37 14", "05":"7D", "04":"33", "06":"7E",
              "08":"82", "07":"80", "09":"80"}
    if cmd in example:
        s = example[cmd]
    elif cmd[:2] in ("01", "02") and cmd[2:4] in values:
        prefix = "41 " + cmd[2:4] if cmd.startswith("01") else "42 " + cmd[2:4]+" 00"
        s = prefix + " " + values[cmd[2:4]]
    else:
        return ["NO DATA"]
    return [f"7E8 {len(bytes.fromhex(s)):02X} {s}"]


PROMPT = """You are Donna, doing preliminary triage on one 2014 Ford F-150 5.0L V8.
Review the latest measurements, trends and codes. Compare previous session only
if conditions match. Missing data is unknown. Permanent codes may be historical.
Decide for yourself if anything looks unusual. Cite actual readings. Don't invent
history or assert a diagnosis. No driving instructions. Return exactly three lines:
NORMAL or WATCH or FLAG followed by your confidence
Observation with evidence
Next check for a human reviewer"""

def ask(port, data):
    body = json.dumps(dict(model="local", temperature=0.1, max_tokens=150,
        messages=[dict(role="system",content=PROMPT),
                  dict(role="user",content=json.dumps(data,separators=(",",":")))]))
    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=90)) as conn:
        conn.request("POST","/v1/chat/completions",body,{"Content-Type":"application/json"})
        r=conn.getresponse()
        if r.status != 200:
            raise RuntimeError(f"Local Qwen HTTP {r.status}: {r.read(250)!r}")
        choice=json.load(r)["choices"][0]
        reply=choice["message"]["content"].strip()
        if not reply or choice.get("finish_reason")=="length":
            raise ValueError("Empty or truncated model reply: "+reply)
        return "".join(c for c in reply if c.isprintable() or c=="\n")

def analyze(path, session, port, finished, demo):
    with closing(sqlite3.connect(path,timeout=10)) as db:
        last=0
        while True:
            done=finished.is_set()
            row=db.execute("SELECT rowid,t FROM samples WHERE session=? ORDER BY rowid DESC LIMIT 1",(session,)).fetchone()
            if row and row[0]!=last:
                last,t=row
                recent=db.execute("SELECT t,data FROM samples WHERE session=? AND t>=? AND rowid<=? ORDER BY rowid",(session,t-60,last)).fetchall()
                prior=db.execute("SELECT t,data FROM samples WHERE session<>? ORDER BY rowid DESC LIMIT 1",(session,)).fetchone()
                keys=[m[0] for m in MEASURES.values()]
                def vector(item):
                    stamp,raw=item
                    d=json.loads(raw)
                    return [round(stamp-t,2)]+[d.get(k) for k in keys]
                current=json.loads(recent[-1][1])
                points=[recent[round(i*(len(recent)-1)/5)] for i in range(6)] if len(recent)>6 else recent
                data=dict(columns=["seconds_relative_to_latest"]+keys,
                          recent=[vector(p) for p in points],
                          prior_session_last=vector(prior) if prior else None,
                          codes=current["codes"],code_age_s=current["code_age_s"],simulated=demo)
                try:
                    reply=ask(port,data)
                    state="assessment"
                except Exception as e:
                    reply=f"Model unavailable or invalid response ({e}). No assessment."
                    state="error"
                with db:
                    cur=db.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?)",(session,last,now(),json.dumps(data),state,reply))
                print(f"\n{'DEMO' if demo else 'Donna'} #{cur.lastrowid} | sample {last} | age {time.time()-t:.1f}s\n{reply}",flush=True)
            if done:
                return
            finished.wait(5)

def collect(exchange,args):
    pids=supported(exchange)
    if not pids.intersection(MEASURES):
        raise RuntimeError("No supported telemetry found")
    path=Path("donna_demo.sqlite" if args.demo else "donna_f150.sqlite").resolve()
    print("History",path)
    session=uuid.uuid4().hex
    stop=threading.Event()
    with closing(sqlite3.connect(path,timeout=10)) as db:
        db.executescript("""PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS samples(session TEXT,t REAL,data TEXT);
        CREATE INDEX IF NOT EXISTS by_session ON samples(session,t);
        CREATE TABLE IF NOT EXISTS reviews(session TEXT,sample INTEGER,stamp TEXT,context TEXT,state TEXT,reply TEXT);""")
        worker=threading.Thread(target=analyze,args=(path,session,args.port,stop,args.demo))
        worker.start()
        start=time.monotonic()
        refresh=heartbeat=start
        n=0
        try:
            while True:
                if time.monotonic()>=refresh:
                    dtc=faults(exchange)
                    checked=time.monotonic()
                    refresh=checked+30
                values=sample(exchange,pids)
                if len(values)==1:
                    raise RuntimeError("All readings missing. Check ignition and adapter.")
                values.update(codes=dtc,code_age_s=round(time.monotonic()-checked,1))
                with db:
                    db.execute("INSERT INTO samples VALUES(?,?,?)",(session,time.time(),json.dumps(values)))
                n+=1
                clock=time.monotonic()
                if clock>=heartbeat:
                    print(now(),n,"samples",values,flush=True)
                    heartbeat=clock+10
                if not worker.is_alive():
                    raise RuntimeError("Review thread stopped")
                if args.seconds and clock-start>=args.seconds:
                    break
                time.sleep(0.25 if args.demo else 0.01)
        finally:
            stop.set()
            print("Collection stopped. Finishing local review...",flush=True)
            worker.join()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    for name in ("demo","live","list"):
        mode.add_argument("--"+name,action="store_true")
    parser.add_argument("--port",type=int,default=8080,help="Local llama-server HTTP port")
    parser.add_argument("--seconds",type=int,help="Collection duration, 0 for continuous")
    args=parser.parse_args()
    if args.seconds is None:
        args.seconds=3 if args.demo else 60
    if args.seconds<0:
        parser.error("Use a nonnegative duration")
    if args.list:
        print(*ports(),sep="\n") if ports() else print("No USB serial devices detected")
        return
    if args.demo:
        print("DEMO ONLY. Simulated truck data, real local model request.")
        return collect(demo_exchange,args)
    print("Park outdoors, parking brake set. Close other OBD apps. Connect with ignition off.")
    port=choose_port()
    if input("Confirm your 2014 F-150 only. Start engine in Park, type F150 to begin: ")!="F150":
        return
    fd=os.open(port,os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            identify(fd)
            for cmd in SETUP:
                if "OK" not in send(fd,cmd):
                    raise RuntimeError("Adapter rejected "+cmd)
            collect(lambda cmd:send(fd,cmd),args)
        finally:
            termios.tcsetattr(fd,termios.TCSANOW,old)
    finally:
        os.close(fd)

if __name__=="__main__":
    os.umask(0o077)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Stopped")
    except (RuntimeError,OSError,ValueError,sqlite3.Error,termios.error) as e:
        sys.exit(str(e))
