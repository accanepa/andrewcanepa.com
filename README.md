# andrewcanepa.com

Personal portfolio web application demonstrating software engineering, DevSecOps, and security automation through an integrated CI/CD pipeline, automated security testing, and secure deployment practices.

**Website:** [https://andrewcanepa.com](https://andrewcanepa.com)

**Project status:** In development. The architecture, security controls, and pipeline described below represent the planned implementation.

## Overview

This project is designed to showcase my professional experience, technical skills, education, and cybersecurity projects while serving as a practical demonstration of the secure software development lifecycle.

The goal is to develop an initial Python 3 web application, transition its application logic to Rust, and deploy the production application through Cloudflare. Security is incorporated throughout the development process, from initial design and implementation to automated testing, deployment, and continuous monitoring.

## Project Objectives

* Develop a responsive and accessible portfolio application.
* Build and validate application logic using Python 3 before transitioning to Rust.
* Implement a REST API to support dynamic application functionality.
* Develop a custom CAPTCHA to demonstrate bot mitigation and secure request validation.
* Automate application builds, testing, security scanning, and deployment.
* Manage infrastructure and deployment configuration through version control.
* Document security decisions, architecture, and development practices.

## Planned Technology Stack

| Category | Technology |
| :--- | :--- |
| Programming languages | Python 3, Rust |
| Prototype framework | FastAPI |
| Frontend | Leptos, HTML, CSS, WebAssembly |
| Backend | Axum, Cloudflare Workers Rust SDK |
| Package management | pip, Cargo |
| Version control | Git, GitHub |
| CI/CD | GitHub Actions |
| Deployment | Cloudflare Workers, Wrangler |
| Infrastructure as Code | Terraform |
| Testing | pytest, Cargo Test |
| Code quality | Ruff, Rustfmt, Clippy |
| Static application security testing (SAST) | Bandit, Semgrep |
| Software composition analysis (SCA) | pip-audit, Cargo Audit, Dependabot |
| Secret scanning | Gitleaks |
| Dynamic application security testing (DAST) | OWASP ZAP |
| Application security | Cloudflare WAF, custom CAPTCHA |
| Challenge state | Cloudflare Durable Objects, subject to implementation |

## Application Architecture

```mermaid
flowchart TD
    A[Website Visitor] --> B[Cloudflare]
    B --> C[Leptos Frontend]
    C --> D[Axum REST API]
    D --> E[Rust CAPTCHA Engine]
    E --> F[Cloudflare Durable Objects]
```

The production application is intended to serve its frontend and API through Cloudflare Workers. Rust dependencies will be evaluated for WebAssembly compatibility before deployment.

## DevSecOps Pipeline

```mermaid
flowchart TD
    A[GitHub Push or Pull Request] --> B[Formatting and Linting]
    B --> C[Unit and Integration Tests]
    C --> D[SAST, Dependency and Secret Scanning]
    D --> E[Build Application]
    E --> F[Deploy to Staging]
    F --> G[DAST and Integration Testing]
    G --> H{Security and Quality Gates Passed?}
    H -->|Yes| I[Approved Production Deployment]
    H -->|No| J[Block Deployment and Remediate]
    I --> K[Monitoring and Feedback]
```

GitHub Actions will automate the pipeline. Production deployment will be restricted to approved changes that satisfy the defined security and quality requirements. Cloudflare credentials will be managed through GitHub Secrets and scoped to the minimum required permissions.

## Security Features

* Server side input validation and secure error handling
* CAPTCHA challenge expiration, attempt limits, and replay prevention
* Accessible alternatives to visual CAPTCHA challenges
* Rate limiting and bot mitigation
* HTTPS and secure HTTP response headers
* Dependency vulnerability management and automated security scanning
* Protection of sensitive configuration and deployment credentials
* Security event logging and application monitoring

The custom CAPTCHA is an educational security engineering component, not a guarantee of bot prevention. It will be evaluated alongside other protective controls before production use.

## Proposed Repository Structure

```text
andrewcanepa.com/
├── .github/
│   └── workflows/
├── prototype/
├── frontend/
├── backend/
├── infrastructure/
├── security/
├── tests/
├── docs/
├── .gitignore
├── LICENSE
└── README.md
```

## Development Roadmap

* [ ] Establish repository structure and development environment.
* [ ] Develop the Python 3 prototype.
* [ ] Implement the custom CAPTCHA and associated security tests.
* [ ] Convert the prototype to Rust and verify equivalent functionality.
* [ ] Establish the automated DevSecOps pipeline.
* [ ] Configure Cloudflare staging and production environments.
* [ ] Perform application security and integration testing.
* [ ] Deploy the production Rust web application.
* [ ] Document architecture, installation, testing, and maintenance procedures.

Local installation and deployment instructions will be added as the corresponding application components become available.

## Author

**Andrew Canepa**

United States Air Force Veteran and Cyber Operations student with professional interests in Software Engineering, DevSecOps, and Security Automation.

* [Portfolio](https://andrewcanepa.com)
* [LinkedIn](https://www.linkedin.com/in/andrew-canepa/)
* [Support](mailto:administrator@andrewcanepa.com)
