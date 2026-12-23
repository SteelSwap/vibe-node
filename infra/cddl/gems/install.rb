# Install one pinned gem bundle into its own GEM_HOME.
#
#   ruby install.rb <bundle>.sha256 /opt/gems/<bundle>
#
# Every gem is downloaded from rubygems.org and checked against the SHA-256
# in the list (taken from the nix gemset that the Haskell CI uses) before
# `gem install --local --ignore-dependencies`, so nothing unpinned is ever
# resolved. Each bundle gets its own GEM_HOME, as nixpkgs' bundlerApp gives
# `cddl`, `cbor-diag` and `cddlc` their own closures (they pin different
# cbor-diag and treetop versions).
require "digest"
require "fileutils"
require "net/http"
require "uri"

list, gem_home = ARGV
abort "usage: install.rb LIST GEM_HOME" unless list && gem_home

dir = File.join(gem_home, "cache-src")
FileUtils.mkdir_p(dir)
files = File.readlines(list, chomp: true).reject { |l| l.empty? || l.start_with?("#") }.map do |line|
  sha, name = line.split(/\s+/, 2)
  path = File.join(dir, name)
  uri = URI("https://rubygems.org/downloads/#{name}")
  body = nil
  5.times do
    res = Net::HTTP.get_response(uri)
    if res.is_a?(Net::HTTPRedirection)
      uri = URI(res["location"])
      next
    end
    raise "#{name}: HTTP #{res.code}" unless res.is_a?(Net::HTTPSuccess)
    body = res.body
    break
  end
  raise "#{name}: too many redirects" if body.nil?
  got = Digest::SHA256.hexdigest(body)
  raise "#{name}: sha256 #{got} != pinned #{sha}" unless got == sha
  File.binwrite(path, body)
  path
end

ok = system("gem", "install", "--local", "--ignore-dependencies", "--no-document",
            "--install-dir", gem_home, "--bindir", File.join(gem_home, "bin"), *files)
abort "gem install failed" unless ok
FileUtils.rm_rf(dir)
