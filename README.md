# VM & Docker — Terminal Commands

Run these commands from your Debian host terminal.

## 1. Start KVM virtual machine

```bash
sudo virsh -c qemu:///system start benchmark-vm
```

## 2. Start Docker container

```bash
sudo docker start benchmark-container
```

## 3. Check both are running

```bash
sudo virsh -c qemu:///system list --all
sudo docker ps
```

## 4. Open both websites

**KVM:**

```bash
xdg-open http://192.168.122.245/
```

**Docker:**

```bash
xdg-open http://127.0.0.1:8080/
```

If the VM website does not open, check its current IP address and use that address instead:

```bash
sudo virsh -c qemu:///system domifaddr benchmark-vm --source lease
```

## 5. Stop both after demonstration

```bash
sudo virsh -c qemu:///system shutdown benchmark-vm
sudo docker stop benchmark-container
```

No rebuilding or reinstalling is required.

ssh-i~/.ssh/vm_benchmarkubuntu@"$VM_IP"'
sudocp/etc/nginx/nginx.conf/etc/nginx/nginx.conf.original
sudoinstall-m644/tmp/index.html/var/www/html/index.html
sudoinstall-m644/tmp/nginx.conf/etc/nginx/nginx.conf
sudonginx-t&&sudosystemctlrestartnginx
