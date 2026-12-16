# Product Demo - Network

Network automation demonstrations from the Ansible Product Demos collection.

## What it Creates

Job templates for network automation scenarios:

- **NETWORK | Backup Running Configs** - Backup device configurations
- **NETWORK | Compliance Check** - Network compliance validation
- **NETWORK | Generate Report** - Network documentation and reporting
- Multi-vendor support (Cisco, Arista, Juniper, etc.)

## Usage

This native Python add-on can be enabled on its own. It also runs by default when you enable
[Product Demos](../product-demos/README.md).

```bash
# Install Network demos (also installs base if needed)
aap-demo enable product-demo-network

# Disable the Network add-on
aap-demo disable product-demo-network
```

## Prerequisites

- A licensed AAP deployment and `kubectl` with access to the cluster
- Product demos base addon (automatically installed)
- Network devices to manage

## Configuration

After installation, configure in AAP UI:

1. **APD Machine Credential**:
   - Add network device credentials (username/password or SSH key)

2. **Add Network Devices to Inventory**:
   - Navigate to Inventories > "Ansible Product Demos Inventory"
   - Add your network devices with appropriate ansible_network_os variables

## Resources

- [Network Demos Documentation](https://ansible.github.io/product-demos/network/)
- [Product Demos Repository](https://github.com/ansible/product-demos)
