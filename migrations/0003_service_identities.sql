-- 0003_service_identities: service identities and their source scope (M03-1). Spec section 5
-- "Read API": an unattended run's identity is an explicit service identity plus source scope.
--
-- Rules the schema encodes:
--   * A service identity's name is a principal name ([a-z][a-z0-9-]{0,31}, ASCII), so its own
--     principal service:name/<name> always parses.
--   * Its principals are written through brain.core.service_identities, which parses each one;
--     the checks here are defence in depth: no empty value, no whitespace or control character,
--     never public, never a platform (service: or user:) principal.
--   * Its source scope is the rows of service_identity_sources. No rows means no sources, never
--     all sources. Deleting a source removes it from every scope.
--   * Nothing here decides what a service identity may see; brain.permissions does (ADR 0003).

CREATE TABLE service_identities (
    name text PRIMARY KEY,
    description text NOT NULL DEFAULT '',
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT service_identities_name_check CHECK (name ~ '^[a-z][a-z0-9-]{0,31}$')
);
COMMENT ON TABLE service_identities IS
    'Service identities for unattended runs. A disabled identity cannot be loaded.';

CREATE TABLE service_identity_principals (
    name text NOT NULL,
    principal text NOT NULL,
    CONSTRAINT service_identity_principals_pkey PRIMARY KEY (name, principal),
    CONSTRAINT service_identity_principals_name_fk FOREIGN KEY (name)
        REFERENCES service_identities (name) ON DELETE CASCADE,
    CONSTRAINT service_identity_principals_not_blank CHECK (principal <> ''),
    -- Spaces and invisible characters listed explicitly: what [[:space:]] matches depends on the
    -- database locale (no-break space, for example, is not a space under every locale).
    CONSTRAINT service_identity_principals_no_whitespace CHECK (principal !~
        '[[:space:][:cntrl:]\u00a0\u1680\u180e\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ufeff]'),
    CONSTRAINT service_identity_principals_not_reserved
        CHECK (principal <> 'public' AND principal !~ '^(public|service|user):')
);
COMMENT ON TABLE service_identity_principals IS
    'Principals a service identity holds besides its own service:name/<name>. Written only through '
    'brain.core.service_identities, which validates each with parse_principal.';

CREATE TABLE service_identity_sources (
    name text NOT NULL,
    source_id uuid NOT NULL,
    CONSTRAINT service_identity_sources_pkey PRIMARY KEY (name, source_id),
    CONSTRAINT service_identity_sources_name_fk FOREIGN KEY (name)
        REFERENCES service_identities (name) ON DELETE CASCADE,
    CONSTRAINT service_identity_sources_source_fk FOREIGN KEY (source_id)
        REFERENCES sources (id) ON DELETE CASCADE
);
COMMENT ON TABLE service_identity_sources IS
    'The source scope of a service identity. No rows means no sources, never all sources.';
