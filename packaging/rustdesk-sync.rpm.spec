# Built by build.py, which passes in the version and the prepared files.
Name:           rustdesk-sync
Version:        %{app_version}
Release:        1
Summary:        Sync saved RustDesk peers across PCs
License:        LicenseRef-Not-Specified
URL:            https://github.com/linuxkidd/rustdesk-sync
BuildArch:      noarch
Requires:       python3 >= 3.11, libsodium, ca-certificates, /usr/bin/secret-tool
AutoReqProv:    no
%global __os_install_post %{nil}
%global _binary_payload w9.gzdio

%description
Keeps the saved connections of the RustDesk remote desktop client in sync
between your PCs, through a small server you host that can't read them.

%install
cp -a %{app_root}/. %{buildroot}/

%files
/usr/bin/rustdesk-sync
/usr/lib/rustdesk-sync
/usr/share/doc/rustdesk-sync
