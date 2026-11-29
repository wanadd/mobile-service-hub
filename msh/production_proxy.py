"""Generate a review-only Caddy configuration; never starts or reloads a proxy."""
import argparse
import ipaddress
from .production_routes import GET,POST
from .production_runtime import origin

PRIVATE=tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))


def render(api,admin,vpn):
    api=origin(api);admin=origin(admin)
    if api==admin:raise ValueError("Separate origins required")
    network=ipaddress.ip_network(vpn,strict=True)
    if network.version!=4 or network.prefixlen<16 or not any(network.subnet_of(n) for n in PRIVATE):raise ValueError("Explicit restricted RFC1918 VPN network required")
    # The administrative ACL uses the socket peer address, never an incoming
    # X-Forwarded-For header. This design requires direct proxy ingress.
    return '''{
    admin off
    auto_https disable_redirects
}
'''+api+''' {
    request_body {
        max_size 8KB
    }
    @get {
        method GET
        path '''+" ".join(sorted(GET))+'''
    }
    @post {
        method POST
        path '''+" ".join(sorted(POST))+'''
    }
    handle @get {
        reverse_proxy 127.0.0.1:8770
    }
    handle @post {
        reverse_proxy 127.0.0.1:8770
    }
    handle {
        respond "Not found" 404
    }
}
'''+admin+''' {
    request_body {
        max_size 8KB
    }
    @vpn {
        remote_ip '''+str(network)+'''
    }
    handle @vpn {
        reverse_proxy 127.0.0.1:8780
    }
    handle {
        respond "Access denied" 403
    }
}
'''


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--api",required=True);p.add_argument("--admin",required=True);p.add_argument("--vpn",required=True);a=p.parse_args()
    print(render(a.api,a.admin,a.vpn),end="")


if __name__=="__main__":main()
