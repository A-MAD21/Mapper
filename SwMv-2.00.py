#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
CDP crawler → loop-aware map with:
 - strict infra filtering (prune phones/hosts by default)
 - EtherChannel collapse (parse show etherchannel summary)
 - optional VLAN/STP edge annotation (opt-in, show interfaces switchport + show spanning-tree)
 - improved SSH robustness (idle + hard caps + ANSI strip + pager handling)
 - bounded concurrency (ThreadPoolExecutor) for faster crawls
 - CSV/JSON export of nodes/edges (machine readable)
Excluded features: device-id serial merging heuristics and advanced CLI workflow beyond basic args.
Minimal console output: final tables, map saved, export files.
"""

import os
import re
import sys
import json
import csv
import time
import socket
import argparse
import threading
from queue import Queue
from getpass import getpass
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import paramiko
import networkx as nx
from pyvis.network import Network
from jinja2 import Environment, FileSystemLoader

# ---------------- Configuration ----------------
SSH_CONNECT_TIMEOUT = float(os.environ.get("SWMAP_SSH_TIMEOUT", "6.0"))
SSH_BANNER_TIMEOUT = float(os.environ.get("SWMAP_SSH_BANNER_TIMEOUT", "6.0"))
SSH_COMMAND_TIMEOUT = float(os.environ.get("SWMAP_SSH_COMMAND_TIMEOUT", "10.0"))  # per-command hard cap
TELNET_PROBE_TIMEOUT = float(os.environ.get("SWMAP_TELNET_TIMEOUT", "3.0"))
CAPTURE_DIR = os.path.abspath(os.environ.get("SWMAP_CAPTURE_DIR", "captures"))
os.makedirs(CAPTURE_DIR, exist_ok=True)
DISABLE_PAGING_CMD = "terminal length 0"
CDP_CMD = "show cdp neighbors detail"
PO_SUMMARY_CMD = "show etherchannel summary"
SWITCHPORT_CMD = "show interfaces switchport"
STP_INTF_CMD = "show spanning-tree interface {intf} detail"
SAVE_HTML = os.environ.get("SWMAP_SAVE_HTML", "network_map_loops.html")
EXPORT_JSON = os.environ.get("SWMAP_EXPORT_JSON", "network_map.json")
EXPORT_CSV = os.environ.get("SWMAP_EXPORT_CSV", "network_map.csv")
DEFAULT_MAX_WORKERS = int(os.environ.get("SWMAP_MAX_WORKERS", "6"))

# ---------------- Regexes ----------------
DEVICE_ID_RE = re.compile(r"(?m)^Device ID:\s*(.+)$")
INTERFACE_RE = re.compile(r"(?m)^Interface:\s*([A-Za-z][A-Za-z0-9/.\-]+)")
PORT_ID_RE = re.compile(r"(?m)^Port ID(?:\s*\(.*\))?:\s*([A-Za-z][A-Za-z0-9/.\-]+)")
IP_GENERIC_RE = re.compile(r"(?:IP address|IPv4 Address|IP Address):\s*(\d+\.\d+\.\d+\.\d+)", re.IGNORECASE)
MGMT_HEADER_RE = re.compile(r"(?mi)^Management address(?:\(es\))?:")
ANY_IPV4_RE = re.compile(r"(\d+\.\d+\.\d+\.\d+)")
CAPABILITIES_RE = re.compile(r"(?mi)^Platform:\s*.*Capabilities:\s*(.+)$")
PO_LINE_RE = re.compile(r"(?mi)^(?:Group|Ch\s)?\s*(\d+)\s+Po?(\d+)\s+.+$")
PO_MEM_RE = re.compile(r"(?mi)^(?:\s*)(?:(?:\w+\s+)?((?:Gi|Fa|Te|Eth)\d+/\d+(?:/\d+)?)).*$")
ANSI_ESCAPE_RE = re.compile(r'\x1B[@-_][0-?]*[ -/]*[@-~]')

# ---------------- Helpers ----------------
def clean_text(text):
    if text is None:
        return ""
    return ANSI_ESCAPE_RE.sub('', text.replace('\r', ''))

def normalize_ifname(name):
    if not name:
        return "?"
    for a, b in (("GigabitEthernet", "Gi"), ("FastEthernet", "Fa"),
                 ("TenGigabitEthernet", "Te"), ("TenGigE", "Te"),
                 ("Ethernet", "Eth")):
        name = name.replace(a, b)
    return name

def _norm_label(s):
    if s is None:
        return ""
    s = str(s).lower()
    s = re.sub(r"[_\-\.\s]+", " ", s).strip()
    s = re.sub(r"[^\w\s]", "", s)
    return s

def split_cdp_blocks(raw):
    raw = clean_text(raw)
    parts = raw.split("Device ID:")
    return [("Device ID:" + p.strip()) for p in parts[1:]]

def parse_cdp_block(block):
    device_id, ip, local, remote, caps = "?", None, "?", "?", None
    m = DEVICE_ID_RE.search(block)
    if m:
        device_id = m.group(1).strip()
    ips = IP_GENERIC_RE.findall(block)
    if MGMT_HEADER_RE.search(block):
        lines_all = block.splitlines()
        mgmt_lines = []
        collecting = False
        for ln in lines_all:
            if MGMT_HEADER_RE.match(ln):
                collecting = True
                continue
            if collecting:
                if not ln.strip() or ln.strip().endswith(":"):
                    break
                mgmt_lines.append(ln)
        mgmt_blob = "\n".join(mgmt_lines)
        mgmt_ips = ANY_IPV4_RE.findall(mgmt_blob)
        if mgmt_ips:
            ips = mgmt_ips + [i for i in ips if i not in mgmt_ips]
    if ips:
        ip = ips[0]
    mi = INTERFACE_RE.search(block)
    if mi:
        local = normalize_ifname(mi.group(1).strip())
    mp = PORT_ID_RE.search(block)
    if mp:
        remote = normalize_ifname(mp.group(1).strip())
    mc = CAPABILITIES_RE.search(block)
    if mc:
        caps = mc.group(1).strip()
    return device_id, ip, local, remote, caps

def is_infrastructure_caps(caps, include_endpoints=False):
    if caps is None:
        return True  # fallback: include unless user explicitly filters
    caps_l = caps.lower()
    infra = any(k in caps_l for k in ("switch", "router", "repeater", "bridge"))
    if include_endpoints:
        return True
    endpoint = any(k in caps_l for k in ("phone", "host", "ip phone", "pc"))
    return infra and not endpoint

# ---------------- SSH IO robust ----------------
def _ssh_connect_client(ip, username, password, timeout=SSH_CONNECT_TIMEOUT):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(hostname=ip, username=username, password=password,
                   timeout=timeout, banner_timeout=SSH_BANNER_TIMEOUT,
                   look_for_keys=False, allow_agent=False)
    return client

def get_raw_via_ssh(ip, username, password, cmd, idle_timeout=2.0, hard_timeout=SSH_COMMAND_TIMEOUT):
    """
    Run a command over an interactive shell, handle pager by sending space when '--More' is seen,
    stop reading once idle_timeout seconds have passed without data or hard_timeout exceeded.
    Returns (ok:bool, output:str or error)
    """
    ssh = None
    try:
        ssh = _ssh_connect_client(ip, username, password)
        chan = ssh.invoke_shell()
        chan.settimeout(1.0)
        # small helper read
        def recv_all(timeout_seconds=0.2):
            out = ""
            t0 = time.time()
            while time.time() - t0 < timeout_seconds:
                try:
                    if chan.recv_ready():
                        out += chan.recv(65535).decode("utf-8", "ignore")
                        t0 = time.time()
                    else:
                        time.sleep(0.03)
                except Exception:
                    break
            return out
        # flush banner
        time.sleep(0.1)
        _ = recv_all(0.3)
        # disable paging
        chan.send(DISABLE_PAGING_CMD + "\n")
        time.sleep(0.1)
        _ = recv_all(0.3)
        # send command
        chan.send(cmd + "\n")
        full_out = ""
        start_time = time.time()
        last_recv = time.time()
        while True:
            # hard timeout
            if time.time() - start_time > hard_timeout:
                break
            chunk = recv_all(0.5)
            if chunk:
                full_out += chunk
                last_recv = time.time()
                # pager handling (simple)
                if "--More--" in chunk or "--More" in chunk or "(q)uit" in chunk:
                    try:
                        chan.send(" ")
                    except Exception:
                        pass
                    time.sleep(0.05)
                    continue
            else:
                if time.time() - last_recv > idle_timeout:
                    break
        try:
            chan.close()
        except Exception:
            pass
        try:
            ssh.close()
        except Exception:
            pass
        return True, clean_text(full_out)
    except Exception as e:
        try:
            if ssh:
                ssh.close()
        except Exception:
            pass
        return False, str(e)

# Convenience wrappers
def get_raw_cdp_via_ssh(ip, username, password):
    return get_raw_via_ssh(ip, username, password, CDP_CMD)

def get_raw_po_via_ssh(ip, username, password):
    return get_raw_via_ssh(ip, username, password, PO_SUMMARY_CMD)

def get_raw_switchport_via_ssh(ip, username, password):
    return get_raw_via_ssh(ip, username, password, SWITCHPORT_CMD)

def get_raw_stp_intf_via_ssh(ip, username, password, intf):
    return get_raw_via_ssh(ip, username, password, STP_INTF_CMD.format(intf=intf), hard_timeout=10.0)

def try_ssh_connect(ip, username, password):
    try:
        client = _ssh_connect_client(ip, username, password)
        client.close()
        return True, None
    except Exception as e:
        return False, str(e)

def try_telnet_probe(ip, timeout=TELNET_PROBE_TIMEOUT):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, 23))
        s.close()
        return True, None
    except Exception as e:
        return False, str(e)

# ---------------- EtherChannel parsing & collapse ----------------
def parse_etherchannel_summary(raw):
    raw = clean_text(raw)
    po_map = {}
    lines = raw.splitlines()
    current_po = None
    for ln in lines:
        m = PO_LINE_RE.search(ln)
        if m:
            group = int(m.group(1))
            po_num = int(m.group(2))
            current_po = f"Po{po_num}"
            po_map[current_po] = {"group": group, "members": []}
            continue
        if current_po:
            mm = PO_MEM_RE.search(ln)
            if mm:
                iface = normalize_ifname(mm.group(1))
                if iface:
                    po_map[current_po]["members"].append(iface)
    return po_map

def collapse_portchannel_edges(G, local_ip, po_map):
    if not po_map:
        return
    # map member->Po
    member_to_po = {}
    for po, info in po_map.items():
        for m in info["members"]:
            member_to_po[m] = po
    # find edges incident to local_ip
    incident = []
    for u, v, d in list(G.edges(data=True)):
        if u == local_ip or v == local_ip:
            if v == local_ip:
                u, v = v, u
            incident.append((u, v, d))
    grouped = defaultdict(list)  # (peer,po) -> list of (edge attrs, member)
    for u, v, d in incident:
        desc = d.get("desc", "")
        local_if = desc.split("→")[0].strip() if "→" in desc else desc
        local_if = normalize_ifname(local_if)
        po = member_to_po.get(local_if)
        if po:
            grouped[(v, po)].append((u, v, d, local_if))
    for (peer, po), lst in grouped.items():
        if not lst:
            continue
        if len(lst) == 1:
            u, v, d, m = lst[0]
            d["desc"] = f"{po} (member {m})"
            continue
        rep_u, rep_v, rep_d, _ = lst[0]
        members = [item[3] for item in lst]
        rep_d["desc"] = f"{po} (members: {', '.join(sorted(set(members)))})"
        for u, v, d, _ in lst[1:]:
            try:
                G.remove_edge(u, v)
            except Exception:
                pass

# ---------------- STP/VLAN annotation helpers ----------------
def parse_switchport_for_interface_block(raw):
    """
    Parse 'show interfaces switchport' output and return dict mapping local-if -> {mode, access_vlan, trunk_vlans_allowed}
    This is a heuristic parser accommodating common IOS formats.
    """
    raw = clean_text(raw)
    lines = raw.splitlines()
    result = {}
    current_if = None
    for ln in lines:
        ln = ln.strip()
        m_if = re.match(r"^Name:\s*(\S+)", ln)
        if m_if:
            current_if = normalize_ifname(m_if.group(1))
            result[current_if] = {}
            continue
        m_intf = re.match(r"^(\S+) is .*", ln)
        if m_intf and ("is " in ln) and current_if is None:
            # some outputs start with interface line
            current_if = normalize_ifname(m_intf.group(1))
            result.setdefault(current_if, {})
        if current_if:
            m_mode = re.search(r"Operational Mode:\s*(\S+)", ln)
            if m_mode:
                result[current_if]['mode'] = m_mode.group(1)
            m_acc = re.search(r"Access Mode VLAN:\s*(\d+)", ln)
            if m_acc:
                result[current_if]['access_vlan'] = int(m_acc.group(1))
            m_trunk = re.search(r"Trunking Native Mode VLAN:\s*(\d+)", ln)
            if m_trunk:
                result[current_if]['native_vlan'] = int(m_trunk.group(1))
            m_allowed = re.search(r"Trunking VLANs Enabled:\s*(.+)$", ln)
            if m_allowed:
                vl = m_allowed.group(1).strip()
                result[current_if]['trunk_vlans'] = vl
    return result

def parse_stp_interface_state(raw):
    """
    Heuristic: parse spanning-tree interface detail and return mapping vlan->state (forwarding/blocked)
    """
    raw = clean_text(raw)
    mapping = {}
    # simple: look for lines like "VLAN0001 is forwarding" or "VLAN0021 is blocking"
    for ln in raw.splitlines():
        ln = ln.strip()
        m = re.match(r"VLAN\s*([\d]+)\s+is\s+(\w+)", ln, re.I)
        if m:
            mapping[int(m.group(1))] = m.group(2).lower()
        else:
            m2 = re.search(r"Root ID for VLAN\s*([\d]+)", ln, re.I)
            if m2:
                # not ideal, skip
                pass
    return mapping

# ---------------- Graph dedupe / loop detection ----------------
def merge_placeholders(G):
    placeholders = [n for n in list(G.nodes()) if isinstance(n, str) and n.endswith("_unreachable")]
    if not placeholders:
        return
    label_to_nodes = {}
    for n in G.nodes():
        if n in placeholders:
            continue
        lbl = _norm_label(G.nodes[n].get("label", n))
        label_to_nodes.setdefault(lbl, []).append(n)
    for ph in placeholders:
        ph_meta = (G.nodes[ph].get("device_id") or G.nodes[ph].get("label") or ph.replace("_unreachable", ""))
        ph_norm = _norm_label(ph_meta)
        candidates = label_to_nodes.get(ph_norm, [])[:]
        if not candidates:
            for n in G.nodes():
                if n == ph:
                    continue
                if _norm_label(G.nodes[n].get('label', n)) == ph_norm:
                    candidates.append(n)
        if not candidates:
            continue
        real = candidates[0]
        for nbr, attrs in list(G[ph].items()):
            if nbr == real:
                continue
            if G.has_edge(real, nbr):
                old = G[real][nbr].get('desc', '')
                add = attrs.get('desc', '')
                if add and add not in old:
                    G[real][nbr]['desc'] = (old + " ; " + add) if old else add
            else:
                G.add_edge(real, nbr, **attrs)
            try:
                G.remove_edge(ph, nbr)
            except Exception:
                pass
        try:
            G.remove_node(ph)
        except Exception:
            pass

def collapse_duplicate_labels(G):
    label_map = defaultdict(list)
    for n in list(G.nodes()):
        lbl = _norm_label(G.nodes[n].get("label", n))
        label_map[lbl].append(n)
    for lbl, nodes in label_map.items():
        if len(nodes) < 2:
            continue
        rep = None
        for n in nodes:
            if re.match(r"^\d+\.\d+\.\d+\.\d+$", str(n)):
                rep = n
                break
        if rep is None:
            rep = nodes[0]
        for n in nodes:
            if n == rep:
                continue
            for nbr, attrs in list(G[n].items()):
                if nbr == rep:
                    continue
                if G.has_edge(rep, nbr):
                    old = G[rep][nbr].get('desc', '')
                    add = attrs.get('desc', '')
                    if add and add not in old:
                        G[rep][nbr]['desc'] = (old + " ; " + add) if old else add
                else:
                    G.add_edge(rep, nbr, **attrs)
                try:
                    G.remove_edge(n, nbr)
                except Exception:
                    pass
            try:
                G.remove_node(n)
            except Exception:
                pass

def mark_loop_edges(G):
    for u, v in G.edges():
        if 'loop' in G[u][v]:
            del G[u][v]['loop']
    cycles = nx.cycle_basis(G)
    flagged = set()
    for cycle in cycles:
        for a, b in zip(cycle, cycle[1:] + cycle[:1]):
            key = tuple(sorted((a, b)))
            flagged.add(key)
    for a, b in flagged:
        if G.has_edge(a, b):
            G[a][b]['loop'] = True

# ---------------- Concurrency-safe crawl ----------------
class Crawler:
    def __init__(self, username, password, include_endpoints=False, annotate_stp=False, max_workers=DEFAULT_MAX_WORKERS):
        self.username = username
        self.password = password
        self.include_endpoints = include_endpoints
        self.annotate_stp = annotate_stp
        self.graph = nx.Graph()
        self.lock = threading.Lock()
        self.seen_ips = set()
        self.queue = Queue()
        self.aggregated = []
        self.po_cache = {}  # ip -> po_map
        self.switchport_cache = {}  # ip -> parsed switchport dict
        self.stp_cache = {}  # (ip,intf) -> stp mapping
        self.max_workers = max_workers

    def add_seed(self, ip):
        with self.lock:
            self.seen_ips.add(ip)
            self.graph.add_node(ip, label=ip)
        self.queue.put((ip, None))  # (ip, discovered_from)

    def fetch_po_map(self, ip):
        if ip in self.po_cache:
            return self.po_cache[ip]
        ok, raw = get_raw_po_via_ssh(ip, self.username, self.password)
        if ok:
            po_map = parse_etherchannel_summary(raw)
        else:
            po_map = {}
        self.po_cache[ip] = po_map
        return po_map

    def fetch_switchport_map(self, ip):
        if ip in self.switchport_cache:
            return self.switchport_cache[ip]
        ok, raw = get_raw_switchport_via_ssh(ip, self.username, self.password)
        if ok:
            parsed = parse_switchport_for_interface_block(raw)
        else:
            parsed = {}
        self.switchport_cache[ip] = parsed
        return parsed

    def worker(self):
        while True:
            try:
                ip, discovered_from = self.queue.get(timeout=0.5)
            except Exception:
                return
            try:
                self.process_node(ip, discovered_from)
            finally:
                self.queue.task_done()

    def process_node(self, ip, discovered_from):
        # fetch CDP
        ok, raw = get_raw_cdp_via_ssh(ip, self.username, self.password)
        if not ok:
            # try simple reachability probe
            tel_ok, _ = try_telnet_probe(ip)
            # mark unreachable if needed, but skip
            return
        # save capture
        try:
            with open(os.path.join(CAPTURE_DIR, f"{ip}.cdp.txt"), "w", encoding="utf-8") as fh:
                fh.write(raw)
        except Exception:
            pass
        # parse blocks
        blocks = split_cdp_blocks(raw)
        # fetch EtherChannel info for this switch (used to collapse edges later)
        po_map = self.fetch_po_map(ip)
        # optionally parse switchport map for VLAN annotation
        switchport_map = {}
        if self.annotate_stp:
            switchport_map = self.fetch_switchport_map(ip)
        # iterate neighbor blocks
        for b in blocks:
            did, nbr_ip, local_if, remote_if, caps = parse_cdp_block(b)
            # store aggregated row
            with self.lock:
                self.aggregated.append((did, nbr_ip, local_if, remote_if, caps, ip))
            # capability filter
            if not is_infrastructure_caps(caps, include_endpoints=self.include_endpoints):
                continue
            peer_node = nbr_ip or f"{did}_unreachable"
            with self.lock:
                if not self.graph.has_node(peer_node):
                    self.graph.add_node(peer_node, label=did)
                    if nbr_ip is None:
                        self.graph.nodes[peer_node]['device_id'] = did
                # add edge from ip->peer_node with desc
                desc = f"{local_if} → {remote_if}"
                # attach source/seen metadata
                self.graph.add_edge(ip, peer_node, desc=desc, seen_from=ip)
            # enqueue discovered IPs
            if nbr_ip and nbr_ip not in self.seen_ips:
                with self.lock:
                    self.seen_ips.add(nbr_ip)
                self.queue.put((nbr_ip, ip))
        # after processing this node, collapse Po members for edges incident to it
        with self.lock:
            collapse_portchannel_edges(self.graph, ip, po_map)
        # annotate STP/VLAN per edge if requested
        if self.annotate_stp:
            # map local interface -> switchport info
            for u, v, d in list(self.graph.edges(data=True)):
                if u != ip:
                    continue
                desc = d.get('desc', '')
                local_if = desc.split("→")[0].strip() if "→" in desc else desc
                local_if = normalize_ifname(local_if)
                # get cached switchport data
                sp = switchport_map.get(local_if, {})
                if sp:
                    with self.lock:
                        d.setdefault('vlans', {}).update(sp)
                # fetch stp per intf
                ok2, stp_raw = get_raw_stp_intf_via_ssh(ip, self.username, self.password, local_if)
                if ok2:
                    stp_map = parse_stp_interface_state(stp_raw)
                    with self.lock:
                        d.setdefault('stp', {}).update(stp_map)
        # done

    def run(self):
        workers = min(self.max_workers, max(1, len(self.seen_ips) + 1))
        with ThreadPoolExecutor(max_workers=self.max_workers) as exe:
            futures = []
            # start worker threads as futures that consume queue
            for _ in range(self.max_workers):
                futures.append(exe.submit(self.worker))
            # wait for queue to be empty
            self.queue.join()
            # workers will exit after timeout
            for f in futures:
                f.cancel()

# ---------------- Output helpers ----------------
def print_aggregated_table(rows):
    print("Idx | Device ID | IP | Local IF | Remote IF | Seen From")
    print("--- | --- | --- | --- | --- | ---")
    sorted_rows = sorted(rows, key=lambda r: (_norm_label(r[0]) if r[0] else "", r[1] or ""))
    for idx, (did, ip, local, remote, caps, seen_from) in enumerate(sorted_rows, 1):
        print(f"{idx:02d} | {did} | {ip or 'N/A'} | {local} | {remote} | {seen_from}")

def print_switch_members_table(G):
    rows = []
    for node in sorted(G.nodes(), key=lambda x: str(G.nodes[x].get("label", x)).lower()):
        label = G.nodes[node].get("label", node)
        neighs = []
        for nbr in sorted(G.neighbors(node), key=lambda x: str(G.nodes[x].get("label", x)).lower()):
            nbr_label = G.nodes[nbr].get("label", nbr)
            neighs.append(f"{nbr_label}({nbr})")
        rows.append((label, node, "; ".join(neighs)))
    print("Switch Label | Node ID | Neighbors")
    print("--- | --- | ---")
    for label, nodeid, neighs in rows:
        print(f"{label} | {nodeid} | {neighs}")

def visualize_better(G, out_html=SAVE_HTML):
    merged = {}
    for u, v, d in G.edges(data=True):
        key = frozenset((u, v))
        desc = d.get('desc', '')
        if key not in merged:
            merged[key] = {"u": u, "v": v, "desc": desc or "", "count": 1, "loop": d.get('loop', False), "stp": d.get('stp', {})}
        else:
            merged[key]["count"] += 1
            if desc:
                if merged[key]["desc"]:
                    merged[key]["desc"] += " ; " + desc
                else:
                    merged[key]["desc"] = desc
            merged[key]["loop"] = merged[key]["loop"] or d.get('loop', False)
            merged[key]["stp"].update(d.get('stp', {}))
    net = Network(height="800px", width="100%", directed=False)
    options_json = """
    {
      "physics": {
        "enabled": true,
        "barnesHut": { "gravitationalConstant": -2000, "centralGravity": 0.3, "springLength": 200, "springConstant": 0.02, "damping": 0.4 },
        "minVelocity": 0.75
      }
    }
    """
    net.set_options(options_json)
    for n in G.nodes():
        label = G.nodes[n].get("label", n)
        net.add_node(n, label=label, color="#97c2fc", shape="dot", physics=True, size=20)
    for info in merged.values():
        u = info["u"]; v = info["v"]; desc = info["desc"]; count = info["count"]
        width = 1 + min(count, 6)
        color = "#ff0000" if info.get("loop") else "#848484"
        # if STP annotated and any vlan blocking -> dashed / greyed
        if info.get("stp"):
            if any(state in ("blocking", "disabled") for state in info["stp"].values()):
                color = "#b5651d"
        smooth = {"enabled": True, "type": "curvedCW", "roundness": 0.12} if info.get("loop") else {"enabled": False}
        net.add_edge(u, v, title=desc, value=width, width=width, color=color, smooth=smooth)
    tpl = os.path.join(Network.__module__.split(".")[0], "templates")
    net.template_env = Environment(loader=FileSystemLoader(tpl))
    net.save_graph(out_html)
    print(f"✅ Map saved: {out_html}")

def export_machine_files(G, aggregated_rows, json_path=EXPORT_JSON, csv_path=EXPORT_CSV):
    nodes = []
    edges = []
    for n in G.nodes():
        nodes.append({"id": n, "label": G.nodes[n].get("label", n), **{k: v for k, v in G.nodes[n].items() if k != 'label'}})
    for u, v, d in G.edges(data=True):
        edge = {"u": u, "v": v, "desc": d.get('desc', ''), "loop": d.get('loop', False), "stp": d.get('stp', {}), "vlans": d.get('vlans', {})}
        edges.append(edge)
    out = {"nodes": nodes, "edges": edges, "aggregated": aggregated_rows}
    try:
        with open(json_path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2, ensure_ascii=False)
    except Exception:
        pass
    # CSV with aggregated rows
    try:
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["Device ID", "IP", "Local IF", "Remote IF", "Capabilities", "Seen From"])
            for row in aggregated_rows:
                w.writerow(row)
    except Exception:
        pass
    print(f"✅ Exported JSON: {json_path}, CSV: {csv_path}")

# ---------------- Main ----------------
def main():
    parser = argparse.ArgumentParser(description="Concurrent CDP crawler (silent)")
    parser.add_argument("--seed", help="Seed IP (required unless SWMAP_SEED set)")
    parser.add_argument("--user", help="SSH username (required unless SWMAP_USER set)")
    parser.add_argument("--password", help="SSH password (not recommended on CLI)")
    parser.add_argument("--pass-file", help="File containing password")
    parser.add_argument("--include-endpoints", action="store_true", help="Include phones/hosts in map")
    parser.add_argument("--annotate-stp", action="store_true", help="Annotate edges with VLAN/STP state (slower)")
    parser.add_argument("--workers", type=int, default=DEFAULT_MAX_WORKERS, help="Max concurrent workers")
    args = parser.parse_args()

    seed = args.seed or os.environ.get("SWMAP_SEED")
    user = args.user or os.environ.get("SWMAP_USER")
    pwd = args.password or os.environ.get("SWMAP_PASS")
    if args.pass_file:
        try:
            with open(args.pass_file, "r", encoding="utf-8") as fh:
                pwd = fh.read().strip()
        except Exception:
            pass
    if not seed or not user or not pwd:
        if not seed:
            seed = input("Seed device IP: ").strip()
        if not user:
            user = input("Username: ").strip()
        if not pwd:
            pwd = getpass("Password: ")

    crawler = Crawler(username=user, password=pwd, include_endpoints=args.include_endpoints,
                      annotate_stp=args.annotate_stp, max_workers=args.workers)
    crawler.add_seed(seed)
    crawler.run()

    # post-process graph
    merge_placeholders(crawler.graph)
    collapse_duplicate_labels(crawler.graph)
    mark_loop_edges(crawler.graph)

    # outputs
    print_aggregated_table(crawler.aggregated)
    print_switch_members_table(crawler.graph)
    visualize_better(crawler.graph, out_html=SAVE_HTML)
    export_machine_files(crawler.graph, crawler.aggregated, json_path=EXPORT_JSON, csv_path=EXPORT_CSV)

if __name__ == "__main__":
    main()