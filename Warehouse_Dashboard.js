class WarehouseDashboard {
    constructor() {
        this.warehouses = [];
        this.selectedWarehouse = null;
        this.scanData = {};
        this.isScanning = false;
        this.currentTab = 'overview';
        
        this.init();
    }
    
    async init() {
        // Load warehouses from text file
        await this.loadWarehouses();
        
        // Set up event listeners
        this.setupEventListeners();
        
        // Initialize tabs
        this.setupTabs();
        
        // Show initial state
        this.showAlert('info', 'Select a warehouse from the list to begin.');
        this.addLog('System ready. ' + this.warehouses.length + ' warehouses loaded.');
    }
    
    async loadWarehouses() {
        try {
            const response = await fetch('warehouses.txt');
            const text = await response.text();
            
            this.warehouses = [];
            const lines = text.split('\n').filter(line => line.trim());
            
            lines.forEach((line, index) => {
                const match = line.match(/(.+?)\s*-\s*(\d+\.\d+\.\d+\.\d+)/);
                if (match) {
                    this.warehouses.push({
                        id: index + 1,
                        name: match[1].trim(),
                        ip: match[2].trim(),
                        lastScan: localStorage.getItem(`scan_${match[2]}_time`) || null,
                        deviceCount: parseInt(localStorage.getItem(`scan_${match[2]}_count`) || '0')
                    });
                }
            });
            
            this.renderWarehouseList();
            
        } catch (error) {
            console.error('Error loading warehouses:', error);
            // Fallback to default warehouses if file doesn't exist
            this.warehouses = [
                { id: 1, name: 'Main Warehouse', ip: '192.168.1.1', lastScan: null, deviceCount: 0 },
                { id: 2, name: 'East Distribution', ip: '192.168.2.1', lastScan: null, deviceCount: 0 },
                { id: 3, name: 'West Storage', ip: '192.168.10.1', lastScan: null, deviceCount: 0 }
            ];
            this.renderWarehouseList();
            this.addLog('warning', 'Using default warehouse list. Create warehouses.txt for custom list.');
        }
    }
    
    renderWarehouseList() {
        const container = document.getElementById('warehouseList');
        container.innerHTML = '';
        
        this.warehouses.forEach(warehouse => {
            const div = document.createElement('div');
            div.className = 'warehouse-item';
            if (this.selectedWarehouse && this.selectedWarehouse.id === warehouse.id) {
                div.classList.add('active');
            }
            
            div.innerHTML = `
                <h3>${warehouse.name}</h3>
                <div class="ip">${warehouse.ip}</div>
                ${warehouse.lastScan ? 
                    `<div style="font-size: 11px; margin-top: 3px;">
                        <i class="fas fa-clock"></i> ${new Date(warehouse.lastScan).toLocaleDateString()}
                    </div>` : ''
                }
            `;
            
            div.addEventListener('click', () => this.selectWarehouse(warehouse));
            container.appendChild(div);
        });
    }
    
    selectWarehouse(warehouse) {
        this.selectedWarehouse = warehouse;
        
        // Update UI
        document.getElementById('selectedWarehouseName').textContent = warehouse.name;
        document.getElementById('scanBtn').disabled = false;
        document.getElementById('exportBtn').disabled = false;
        
        // Update status
        const statusDot = document.getElementById('statusDot');
        const statusText = document.getElementById('statusText');
        
        if (warehouse.lastScan) {
            statusDot.className = 'status-dot status-online';
            statusText.textContent = 'Last scan: ' + new Date(warehouse.lastScan).toLocaleDateString();
        } else {
            statusDot.className = 'status-dot status-offline';
            statusText.textContent = 'Never scanned';
        }
        
        // Re-render list to show active state
        this.renderWarehouseList();
        
        // Load existing scan data
        this.loadScanData();
        
        this.addLog(`Selected warehouse: ${warehouse.name} (${warehouse.ip})`);
    }
    
    loadScanData() {
        const key = `scan_${this.selectedWarehouse.ip}_data`;
        const saved = localStorage.getItem(key);
        
        if (saved) {
            this.scanData = JSON.parse(saved);
            this.updateDashboard();
        } else {
            this.scanData = {};
            this.showNoData();
        }
    }
    
    setupEventListeners() {
        // Scan button
        document.getElementById('scanBtn').addEventListener('click', () => this.startScan());
        
        // Refresh button
        document.getElementById('refreshBtn').addEventListener('click', () => this.refreshData());
        
        // Export button
        document.getElementById('exportBtn').addEventListener('click', () => this.exportData());
        
        // Device search
        document.getElementById('deviceSearch')?.addEventListener('input', (e) => {
            this.filterDevices(e.target.value);
        });
    }
    
    setupTabs() {
        const tabs = document.querySelectorAll('.tab');
        tabs.forEach(tab => {
            tab.addEventListener('click', () => {
                const tabId = tab.getAttribute('data-tab');
                this.switchTab(tabId);
            });
        });
    }
    
    switchTab(tabId) {
        this.currentTab = tabId;
        
        // Update active tab
        document.querySelectorAll('.tab').forEach(t => {
            t.classList.remove('active');
        });
        document.querySelector(`.tab[data-tab="${tabId}"]`).classList.add('active');
        
        // Show active content
        document.querySelectorAll('.tab-content').forEach(c => {
            c.classList.remove('active');
        });
        document.getElementById(`${tabId}Tab`).classList.add('active');
        
        // Render map if needed
        if (tabId === 'map' && this.scanData.nodes) {
            this.renderNetworkMap();
        }
    }
    
    async startScan() {
        if (!this.selectedWarehouse || this.isScanning) return;
        
        this.isScanning = true;
        this.addLog('info', `Starting network scan for ${this.selectedWarehouse.name}...`);
        
        // Update UI
        const scanBtn = document.getElementById('scanBtn');
        scanBtn.disabled = true;
        scanBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Scanning...';
        
        // Show progress bar
        const progressContainer = document.getElementById('progressContainer');
        const progressFill = document.getElementById('progressFill');
        const progressText = document.getElementById('progressText');
        
        progressContainer.style.display = 'block';
        progressFill.style.width = '0%';
        progressText.textContent = 'Connecting to device...';
        
        // Update status
        const statusDot = document.getElementById('statusDot');
        statusDot.className = 'status-dot status-scanning';
        document.getElementById('statusText').textContent = 'Scanning...';
        
        try {
            // Simulate scan progress (in real app, this would call Python backend)
            await this.simulateScanProgress(progressFill, progressText);
            
            // Generate scan results
            const scanResult = await this.performNetworkScan();
            
            // Save results
            this.saveScanResults(scanResult);
            
            // Update warehouse info
            this.selectedWarehouse.lastScan = new Date().toISOString();
            this.selectedWarehouse.deviceCount = scanResult.nodes?.length || 0;
            
            // Update UI
            this.updateDashboard();
            
            this.addLog('success', `Scan completed: Found ${scanResult.nodes?.length || 0} devices`);
            this.showAlert('success', `Scan completed successfully! Found ${scanResult.nodes?.length || 0} network devices.`);
            
        } catch (error) {
            console.error('Scan error:', error);
            this.addLog('error', `Scan failed: ${error.message}`);
            this.showAlert('error', `Scan failed: ${error.message}`);
            
        } finally {
            // Reset UI
            scanBtn.disabled = false;
            scanBtn.innerHTML = '<i class="fas fa-satellite-dish"></i> Start Network Scan';
            progressContainer.style.display = 'none';
            
            // Update status
            const statusDot = document.getElementById('statusDot');
            statusDot.className = 'status-dot status-online';
            document.getElementById('statusText').textContent = 'Last scan: ' + new Date().toLocaleDateString();
            
            this.isScanning = false;
            
            // Save warehouse list with updated scan time
            this.renderWarehouseList();
        }
    }
    
    async simulateScanProgress(progressFill, progressText) {
        const steps = [
            { progress: 10, text: 'Connecting to device...' },
            { progress: 20, text: 'Running CDP discovery...' },
            { progress: 40, text: 'Collecting neighbor data...' },
            { progress: 60, text: 'Parsing network topology...' },
            { progress: 80, text: 'Identifying device types...' },
            { progress: 95, text: 'Generating visualization...' },
            { progress: 100, text: 'Complete!' }
        ];
        
        for (const step of steps) {
            await this.delay(500); // Simulate delay
            progressFill.style.width = `${step.progress}%`;
            progressText.textContent = step.text;
            this.addLog('info', step.text);
        }
        
        await this.delay(500);
    }
    
    async performNetworkScan() {
        // This simulates the actual CDP scanning
        // In production, this would call your Python script
        
        const deviceTypes = ['Switch', 'Router', 'Access Point', 'Firewall', 'Phone', 'PC'];
        const vendors = ['Cisco', 'Juniper', 'Aruba', 'HP', 'Ubiquiti', 'Mikrotik'];
        const platforms = ['Catalyst 2960', 'Nexus 9000', 'MX Router', 'Aruba 2930', 'Ubiquiti Switch'];
        
        const nodes = [];
        const links = [];
        
        // Add seed device
        nodes.push({
            id: this.selectedWarehouse.ip,
            hostname: this.selectedWarehouse.name + '-Core',
            ip: this.selectedWarehouse.ip,
            type: 'Switch',
            vendor: 'Cisco',
            platform: 'Catalyst 9300',
            uptime: '45 days'
        });
        
        // Generate random network devices
        const deviceCount = Math.floor(Math.random() * 15) + 5; // 5-20 devices
        
        for (let i = 1; i <= deviceCount; i++) {
            const deviceType = deviceTypes[Math.floor(Math.random() * 3)]; // Only infrastructure
            const vendor = vendors[Math.floor(Math.random() * vendors.length)];
            const platform = platforms[Math.floor(Math.random() * platforms.length)];
            const ip = `192.168.${Math.floor(i/255) + 1}.${(i % 254) + 1}`;
            
            nodes.push({
                id: ip,
                hostname: `${vendor}-${deviceType.replace(' ', '-')}-${i}`,
                ip: ip,
                type: deviceType,
                vendor: vendor,
                platform: platform,
                uptime: `${Math.floor(Math.random() * 90)} days`
            });
            
            // Create connections
            if (i <= 8) {
                // Connect to core
                links.push({
                    source: this.selectedWarehouse.ip,
                    target: ip,
                    localInterface: `Gi1/${Math.floor(i/2) + 1}`,
                    remoteInterface: `Gi0/1`,
                    speed: i < 5 ? '1Gbps' : '10Gbps'
                });
            } else if (i <= 12) {
                // Connect to distribution
                links.push({
                    source: nodes[Math.floor(Math.random() * 3) + 1].id,
                    target: ip,
                    localInterface: `Gi0/${i-7}`,
                    remoteInterface: `Fa0/1`,
                    speed: '1Gbps'
                });
            }
        }
        
        // Add a loop for detection
        if (nodes.length > 4) {
            links.push({
                source: nodes[2].id,
                target: nodes[3].id,
                localInterface: 'Gi0/24',
                remoteInterface: 'Gi0/24',
                speed: '1Gbps',
                isLoop: true
            });
        }
        
        return {
            nodes: nodes,
            links: links,
            scanTime: new Date().toISOString(),
            summary: {
                totalDevices: nodes.length,
                switches: nodes.filter(n => n.type === 'Switch').length,
                routers: nodes.filter(n => n.type === 'Router').length,
                accessPoints: nodes.filter(n => n.type === 'Access Point').length,
                totalLinks: links.length,
                loopDetected: links.some(l => l.isLoop)
            }
        };
    }
    
    saveScanResults(data) {
        const key = `scan_${this.selectedWarehouse.ip}_data`;
        localStorage.setItem(key, JSON.stringify(data));
        localStorage.setItem(`scan_${this.selectedWarehouse.ip}_time`, data.scanTime);
        localStorage.setItem(`scan_${this.selectedWarehouse.ip}_count`, data.nodes.length.toString());
        
        this.scanData = data;
    }
    
    updateDashboard() {
        if (!this.scanData.nodes) {
            this.showNoData();
            return;
        }
        
        // Update statistics
        const stats = this.scanData.summary || {
            totalDevices: this.scanData.nodes.length,
            switches: this.scanData.nodes.filter(n => n.type === 'Switch').length,
            routers: this.scanData.nodes.filter(n => n.type === 'Router').length,
            accessPoints: this.scanData.nodes.filter(n => n.type === 'Access Point').length,
            totalLinks: this.scanData.links?.length || 0
        };
        
        document.getElementById('statTotalDevices').textContent = stats.totalDevices;
        document.getElementById('statSwitches').textContent = stats.switches;
        document.getElementById('statRouters').textContent = stats.routers;
        document.getElementById('statAPs').textContent = stats.accessPoints;
        document.getElementById('statLinks').textContent = stats.totalLinks;
        document.getElementById('statLastScan').textContent = 
            this.scanData.scanTime ? new Date(this.scanData.scanTime).toLocaleString() : 'Never';
        
        // Show data containers
        document.getElementById('overviewNoData').style.display = 'none';
        document.getElementById('overviewContent').style.display = 'block';
        document.getElementById('mapNoData').style.display = 'none';
        document.getElementById('networkMap').style.display = 'block';
        document.getElementById('devicesNoData').style.display = 'none';
        document.getElementById('devicesContent').style.display = 'block';
        
        // Update recent devices table (overview tab)
        this.updateRecentDevices();
        
        // Update full devices table (devices tab)
        this.updateDevicesTable();
        
        // Render network map if on map tab
        if (this.currentTab === 'map') {
            this.renderNetworkMap();
        }
    }
    
    updateRecentDevices() {
        const tableBody = document.querySelector('#recentDevicesTable tbody');
        tableBody.innerHTML = '';
        
        // Show first 5 devices
        const recentDevices = this.scanData.nodes.slice(0, 5);
        
        recentDevices.forEach(device => {
            const row = document.createElement('tr');
            
            // Get badge class based on device type
            let badgeClass = '';
            if (device.type === 'Switch') badgeClass = 'badge-switch';
            else if (device.type === 'Router') badgeClass = 'badge-router';
            else if (device.type === 'Access Point') badgeClass = 'badge-ap';
            
            row.innerHTML = `
                <td>
                    <div>${device.hostname}</div>
                    ${badgeClass ? `<span class="badge ${badgeClass}">${device.type}</span>` : ''}
                </td>
                <td>${device.ip}</td>
                <td>${device.type}</td>
                <td>${device.localInterface || 'N/A'}</td>
                <td>${device.uptime || 'Unknown'}</td>
            `;
            
            tableBody.appendChild(row);
        });
    }
    
    updateDevicesTable() {
        const tableBody = document.querySelector('#devicesTable tbody');
        tableBody.innerHTML = '';
        
        this.scanData.nodes.forEach(device => {
            // Find connections for this device
            const connections = this.scanData.links?.filter(l => 
                l.source === device.ip || l.target === device.ip
            ) || [];
            
            // Get local interface (first connection)
            let localInterface = 'N/A';
            let remoteInterface = 'N/A';
            
            if (connections.length > 0) {
                const conn = connections[0];
                if (conn.source === device.ip) {
                    localInterface = conn.localInterface;
                    remoteInterface = conn.remoteInterface;
                } else {
                    localInterface = conn.remoteInterface;
                    remoteInterface = conn.localInterface;
                }
            }
            
            const row = document.createElement('tr');
            row.innerHTML = `
                <td>${device.hostname}</td>
                <td>${device.ip}</td>
                <td><span class="badge badge-${device.type.toLowerCase()}">${device.type}</span></td>
                <td>${device.platform || 'Unknown'}</td>
                <td>${localInterface}</td>
                <td>${remoteInterface}</td>
            `;
            
            tableBody.appendChild(row);
        });
    }
    
    filterDevices(searchTerm) {
        const rows = document.querySelectorAll('#devicesTable tbody tr');
        const term = searchTerm.toLowerCase();
        
        rows.forEach(row => {
            const text = row.textContent.toLowerCase();
            row.style.display = text.includes(term) ? '' : 'none';
        });
    }
    
    renderNetworkMap() {
        const container = document.getElementById('networkMap');
        container.innerHTML = '';
        
        if (!this.scanData.nodes || !this.scanData.links) {
            container.innerHTML = '<div style="padding: 20px; text-align: center; color: #666;">No network data available</div>';
            return;
        }
        
        const width = container.clientWidth;
        const height = 400;
        
        // Create SVG
        const svg = d3.select('#networkMap')
            .append('svg')
            .attr('width', width)
            .attr('height', height);
        
        // Create simulation
        const simulation = d3.forceSimulation(this.scanData.nodes)
            .force('link', d3.forceLink(this.scanData.links).id(d => d.id).distance(100))
            .force('charge', d3.forceManyBody().strength(-200))
            .force('center', d3.forceCenter(width / 2, height / 2));
        
        // Create links
        const link = svg.append('g')
            .selectAll('line')
            .data(this.scanData.links)
            .enter()
            .append('line')
            .attr('stroke', d => d.isLoop ? '#dc3545' : '#0066cc')
            .attr('stroke-width', d => d.isLoop ? 3 : 2)
            .attr('stroke-dasharray', d => d.isLoop ? '5,5' : null);
        
        // Create nodes
        const node = svg.append('g')
            .selectAll('circle')
            .data(this.scanData.nodes)
            .enter()
            .append('circle')
            .attr('r', d => d.ip === this.selectedWarehouse.ip ? 12 : 8)
            .attr('fill', d => {
                if (d.ip === this.selectedWarehouse.ip) return '#0066cc';
                if (d.type === 'Switch') return '#28a745';
                if (d.type === 'Router') return '#ffc107';
                if (d.type === 'Access Point') return '#17a2b8';
                return '#6c757d';
            })
            .attr('stroke', '#fff')
            .attr('stroke-width', 2)
            .call(d3.drag()
                .on('start', dragstarted)
                .on('drag', dragged)
                .on('end', dragended));
        
        // Add labels
        const labels = svg.append('g')
            .selectAll('text')
            .data(this.scanData.nodes)
            .enter()
            .append('text')
            .text(d => d.hostname)
            .attr('font-size', 10)
            .attr('dx', 15)
            .attr('dy', 4);
        
        // Tooltip
        const tooltip = d3.select('body').append('div')
            .attr('class', 'tooltip')
            .style('position', 'absolute')
            .style('background', 'white')
            .style('padding', '8px')
            .style('border-radius', '4px')
            .style('box-shadow', '0 2px 4px rgba(0,0,0,0.2)')
            .style('display', 'none');
        
        node.on('mouseover', (event, d) => {
            tooltip.style('display', 'block')
                .html(`
                    <strong>${d.hostname}</strong><br>
                    IP: ${d.ip}<br>
                    Type: ${d.type}<br>
                    Platform: ${d.platform || 'Unknown'}
                `);
        })
        .on('mousemove', (event) => {
            tooltip.style('left', (event.pageX + 10) + 'px')
                .style('top', (event.pageY - 10) + 'px');
        })
        .on('mouseout', () => {
            tooltip.style('display', 'none');
        });
        
        // Update positions on simulation tick
        simulation.on('tick', () => {
            link
                .attr('x1', d => d.source.x)
                .attr('y1', d => d.source.y)
                .attr('x2', d => d.target.x)
                .attr('y2', d => d.target.y);
            
            node
                .attr('cx', d => d.x)
                .attr('cy', d => d.y);
            
            labels
                .attr('x', d => d.x)
                .attr('y', d => d.y);
        });
        
        function dragstarted(event, d) {
            if (!event.active) simulation.alphaTarget(0.3).restart();
            d.fx = d.x;
            d.fy = d.y;
        }
        
        function dragged(event, d) {
            d.fx = event.x;
            d.fy = event.y;
        }
        
        function dragended(event, d) {
            if (!event.active) simulation.alphaTarget(0);
            d.fx = null;
            d.fy = null;
        }
    }
    
    showNoData() {
        // Hide all data containers
        document.getElementById('overviewNoData').style.display = 'block';
        document.getElementById('overviewContent').style.display = 'none';
        document.getElementById('mapNoData').style.display = 'block';
        document.getElementById('networkMap').style.display = 'none';
        document.getElementById('devicesNoData').style.display = 'block';
        document.getElementById('devicesContent').style.display = 'none';
    }
    
    refreshData() {
        if (this.selectedWarehouse) {
            this.loadScanData();
            this.addLog('info', 'Refreshed data for ' + this.selectedWarehouse.name);
            this.showAlert('info', 'Data refreshed');
        } else {
            this.showAlert('info', 'Select a warehouse first');
        }
    }
    
    exportData() {
        if (!this.selectedWarehouse || !this.scanData.nodes) {
            this.showAlert('error', 'No data to export');
            return;
        }
        
        const dataStr = JSON.stringify(this.scanData, null, 2);
        const dataUri = 'data:application/json;charset=utf-8,'+ encodeURIComponent(dataStr);
        
        const exportFileDefaultName = `${this.selectedWarehouse.name.replace(/\s+/g, '_')}_network_${new Date().toISOString().split('T')[0]}.json`;
        
        const linkElement = document.createElement('a');
        linkElement.setAttribute('href', dataUri);
        linkElement.setAttribute('download', exportFileDefaultName);
        linkElement.click();
        
        this.addLog('success', `Exported data for ${this.selectedWarehouse.name}`);
        this.showAlert('success', 'Data exported as JSON file');
    }
    
    showAlert(type, message) {
        const alertArea = document.getElementById('alertArea');
        const alert = document.createElement('div');
        alert.className = `alert alert-${type}`;
        alert.innerHTML = `
            <div style="display: flex; justify-content: space-between; align-items: center;">
                <span>${message}</span>
                <button onclick="this.parentElement.parentElement.style.display='none'" 
                        style="background: none; border: none; font-size: 18px; cursor: pointer; color: inherit;">
                    &times;
                </button>
            </div>
        `;
        
        alertArea.appendChild(alert);
        alert.style.display = 'block';
        
        // Auto-remove after 5 seconds
        setTimeout(() => {
            if (alert.parentNode) {
                alert.style.opacity = '0';
                setTimeout(() => {
                    if (alert.parentNode) {
                        alert.parentNode.removeChild(alert);
                    }
                }, 300);
            }
        }, 5000);
    }
    
    addLog(type, message) {
        const logContainer = document.getElementById('logContainer');
        const logEntry = document.createElement('div');
        logEntry.className = 'log-entry';
        
        const timestamp = new Date().toLocaleTimeString();
        const typeClass = type === 'error' ? 'log-error' : 
                         type === 'success' ? 'log-success' : 'log-info';
        
        logEntry.innerHTML = `
            <span class="log-time">[${timestamp}]</span>
            <span class="${typeClass}"> ${message}</span>
        `;
        
        logContainer.prepend(logEntry);
        
        // Keep only last 50 entries
        const entries = logContainer.querySelectorAll('.log-entry');
        if (entries.length > 50) {
            entries[entries.length - 1].remove();
        }
    }
    
    delay(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }
}

// Initialize the dashboard
document.addEventListener('DOMContentLoaded', () => {
    window.dashboard = new WarehouseDashboard();
});